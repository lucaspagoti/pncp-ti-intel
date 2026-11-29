"""Localiza o Termo de Referência dentro do arquivo do Edital e o recorta (R7.2, ADR 0048).

O arquivo vem do PNCP, é dado de terceiro e pode ser hostil. Por isso este módulo roda num
subprocesso (`executar_isolado`) com limite de memória e de CPU, trabalha só em memória (nada é
extraído para o disco) e devolve um PDF novo, limpo, só com as páginas do TR.

Ordem de localização (a primeira que der certo vale):
1. ZIP: o membro cujo nome indica o TR (`termo de referência`, `anexo i`, `TR`) é o próprio TR;
2. PDF com marcadores (outline): o marcador "Termo de Referência" dá o início e o seguinte, o fim;
3. PDF sem marcadores: a página que abre com o título do TR e o fim na página que abre o
   próximo anexo.

O texto é lido só para achar as páginas e não é guardado.
"""

from __future__ import annotations

import io
import json
import os
import re
import resource
import subprocess
import sys
import unicodedata
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field

from pypdf import PdfReader, PdfWriter
from pypdf.generic import NameObject

VERSAO = 1  # sobe quando a regra muda: as compras já avaliadas são reavaliadas

LIMITE_ARQUIVO = 50 * 1024 * 1024  # bytes baixados
LIMITE_SAIDA = 100 * 1024 * 1024
LIMITE_MEMORIA = 1024 * 1024 * 1024  # RLIMIT_AS do subprocesso (o homelab tem 3,2 GB)
LIMITE_CPU = 90  # segundos de CPU do subprocesso
LIMITE_TEMPO = 120.0  # relógio, no processo pai
LIMITE_PAGINAS = 800
MAX_NIVEIS_ZIP = 2
MAX_MEMBROS_ZIP = 100
MAX_DESCOMPRIMIDO = 200 * 1024 * 1024
MAX_RAZAO_ZIP = 200  # descomprimido / comprimido de um membro: acima disso é zip bomb
MIN_PAGINAS_TR = 2
PAGINAS_DA_AMOSTRA = 12  # páginas lidas para decidir se o PDF tem texto
TEXTO_POR_PAGINA = 8  # caracteres médios por página; abaixo disso o PDF é escaneado

SITUACOES = (
    "ok",
    "nao_localizado",
    "sem_texto",
    "formato_nao_suportado",
    "grande_demais",
    "falhou",
)


class Rejeitado(Exception):
    """Arquivo que não dá para ler ou que viola um limite; `situacao` diz por quê."""

    def __init__(self, situacao: str, motivo: str):
        super().__init__(motivo)
        self.situacao = situacao
        self.motivo = motivo


@dataclass(slots=True)
class Resultado:
    situacao: str
    motivo: str = ""
    origem: str = ""  # paginas_do_pdf | marcador_do_pdf | membro_zip
    fim_por: str = ""  # anexo | marcador | fim_do_arquivo | arquivo_inteiro
    formato: str = ""  # pdf | docx | odt
    pagina_inicial: int | None = None  # 1-based, no arquivo de origem
    pagina_final: int | None = None
    total_paginas: int | None = None
    conteudo: bytes = field(default=b"", repr=False)
    tamanho: int = 0  # bytes do conteúdo; sobra depois de `conteudo` ser descartado


# ---------------------------------------------------------------- texto

JANELA_TOPO = 12  # linhas do topo da página onde o título pode estar (depois do timbre do órgão)
_REF = r"REFER.{0,2}NCIA"  # "REFERÊNCIA" com ou sem acento, ou com o acento perdido na extração
_TITULO_TR = re.compile(rf"TERMO\s+DE\s+{_REF}")
_ID_ANEXO = r"(?P<id>[IVXLC]+|\d{1,2}|[A-Z])"
_ANEXO = re.compile(rf"^ANEXO\s+{_ID_ANEXO}\b")
# Linha que é só o título: "TERMO DE REFERÊNCIA", "ANEXO I - TERMO DE REFERÊNCIA - NOTEBOOKS".
_LINHA_TITULO = re.compile(
    rf"^(?:ANEXO\s+{_ID_ANEXO}\s*[-–—:.]?\s*)?(?:DO\s+EDITAL\s*[-–—:.]?\s*)?"
    rf"TERMO\s+DE\s+{_REF}(?:\s*[-–—:(]\s*.{{0,70}})?$"
)
# Linha de sumário: pontilhado até o número da página, ou item numerado que termina em número.
_PONTILHADO = re.compile(
    r"\.{4,}|(?:\s\.){4,}|^(?:ANEXO|CAPITULO|SECAO|TITULO|\d{1,2}[.)]?)\s.*\s\d{1,4}\s*$"
)


def normalizar(texto: str) -> str:
    """Maiúsculas, sem acento e com espaços colapsados, para casar títulos com PDFs bagunçados."""
    sem_acento = "".join(
        c for c in unicodedata.normalize("NFKD", texto) if not unicodedata.combining(c)
    )
    return re.sub(r"[ \t\u00a0]+", " ", sem_acento.upper())


def linhas_do_topo(texto: str, quantas: int = JANELA_TOPO) -> list[str]:
    """Primeiras linhas não vazias da página, já normalizadas."""
    linhas = [normalizar(linha).strip() for linha in texto.splitlines()]
    return [linha for linha in linhas if linha][:quantas]


def _eh_sumario(topo: list[str]) -> bool:
    return sum(1 for linha in topo if _PONTILHADO.search(linha)) >= 2


def _titulo_isolado(linha: str) -> bool:
    """Linha curta que não é frase corrida nem item de lista (`;` e `,` no fim)."""
    return len(linha) <= 110 and not linha.rstrip().endswith((";", ","))


def abre_com_tr(topo: list[str]) -> tuple[bool, str | None]:
    """(a página abre com o título do TR?, identificador do anexo, se o título o traz)."""
    if _eh_sumario(topo):
        return False, None
    for i, linha in enumerate(topo):
        if _PONTILHADO.search(linha) or not _titulo_isolado(linha):
            continue
        achado = _LINHA_TITULO.match(linha.rstrip(" -–—:."))
        if achado:
            return True, achado.group("id")
        # "ANEXO I" numa linha e "TERMO DE REFERÊNCIA" na seguinte
        solto = _ANEXO.fullmatch(linha.strip(" -–—:."))
        if solto and i + 1 < len(topo) and _LINHA_TITULO.match(topo[i + 1].rstrip(" -–—:.")):
            return True, solto.group("id")
    return False, None


def _especie(identificador: str | None) -> str:
    if identificador is None:
        return ""
    if identificador.isdigit():
        return "num"
    return "rom" if re.fullmatch(r"[IVXLC]+", identificador) else "letra"


def abre_outro_anexo(topo: list[str], anexo_tr: str | None) -> bool:
    """A página abre um anexo de outro número (o TR acabou na página anterior)."""
    if _eh_sumario(topo):
        return False
    for linha in topo:
        if _PONTILHADO.search(linha) or not _titulo_isolado(linha):
            continue
        achado = _ANEXO.match(linha)
        if not achado or re.search(r"\b(DO|AO|DESTE|DESSE)\s+(TERMO|TR)\b", linha):
            continue
        outro = achado.group("id")
        if outro == anexo_tr or _especie(outro) == "letra":
            continue
        if anexo_tr is None or _especie(outro) == _especie(anexo_tr):
            return True
    return False


def paginas_por_texto(total: int, texto: Callable[[int], str]) -> tuple[int, int, str] | None:
    """(primeira, última, como achou o fim), base 0, pelo texto do topo de cada página.

    `texto(i)` extrai a página `i` sob demanda: as páginas depois do fim do TR nunca são lidas.
    """
    inicio = anexo = None
    for i in range(total):
        abre, anexo_id = abre_com_tr(linhas_do_topo(texto(i)))
        if abre:
            inicio, anexo = i, anexo_id
            break
    if inicio is None:
        return None
    for i in range(inicio + 1, total):
        if abre_outro_anexo(linhas_do_topo(texto(i)), anexo):
            return inicio, i - 1, "anexo"
    return inicio, total - 1, "fim_do_arquivo"


# ---------------------------------------------------------------- PDF


def _abrir_pdf(dados: bytes) -> PdfReader:
    try:
        leitor = PdfReader(io.BytesIO(dados), strict=False)
        if leitor.is_encrypted and not leitor.decrypt(""):
            raise Rejeitado("falhou", "PDF protegido por senha")
        n = len(leitor.pages)
    except Rejeitado:
        raise
    except Exception as exc:  # noqa: BLE001 - PDF corrompido, criptografia sem suporte, etc.
        raise Rejeitado("falhou", f"PDF ilegível: {type(exc).__name__}") from exc
    if n == 0:
        raise Rejeitado("falhou", "PDF sem páginas")
    if n > LIMITE_PAGINAS:
        raise Rejeitado("grande_demais", f"{n} páginas (limite {LIMITE_PAGINAS})")
    return leitor


def _extrator(leitor: PdfReader) -> Callable[[int], str]:
    """Texto de cada página, extraído uma vez e só quando pedido."""
    memo: dict[int, str] = {}

    def texto(i: int) -> str:
        if i not in memo:
            try:
                memo[i] = leitor.pages[i].extract_text() or ""
            except Exception:  # noqa: BLE001 - página com fonte quebrada não derruba o resto
                memo[i] = ""
        return memo[i]

    return texto


def _marcadores(leitor: PdfReader) -> list[tuple[int, str, int]]:
    """(profundidade, título, página base 0) de cada marcador, na ordem do documento."""
    achados: list[tuple[int, str, int]] = []

    def andar(itens, nivel: int) -> None:
        for item in itens:
            if isinstance(item, list):
                andar(item, nivel + 1)
                continue
            try:
                pagina = leitor.get_destination_page_number(item)
                titulo = str(item.title or "")
            except Exception:  # noqa: BLE001
                continue
            if pagina is not None and pagina >= 0:
                achados.append((nivel, titulo, pagina))

    try:
        andar(leitor.outline, 0)
    except Exception:  # noqa: BLE001 - outline malformado
        return []
    return achados


def paginas_por_marcador(leitor: PdfReader) -> tuple[int, int, str] | None:
    marcas = _marcadores(leitor)
    total = len(leitor.pages)
    for i, (nivel, titulo, inicio) in enumerate(marcas):
        norma = normalizar(titulo).strip()
        if not _TITULO_TR.search(norma) or len(norma) > 80:
            continue
        for nivel_seguinte, _titulo, pagina in marcas[i + 1 :]:
            if nivel_seguinte <= nivel and pagina > inicio:
                return inicio, pagina - 1, "marcador"
        return inicio, total - 1, "fim_do_arquivo"
    return None


def _recortar(leitor: PdfReader, inicio: int, fim: int) -> bytes:
    """PDF novo só com as páginas [inicio, fim]: sem catálogo de origem, sem ações nem anexos."""
    escritor = PdfWriter()
    for i in range(inicio, fim + 1):
        origem = leitor.pages[i]
        # Tira da página de origem, antes de copiar: o que a cópia traria pelas referências
        # (anexo, ação, anotação) nem chega ao documento novo.
        for chave in ("/AA", "/Annots", "/AF"):  # ações, anotações (links, JS, Launch), anexos
            if NameObject(chave) in origem:
                del origem[NameObject(chave)]
        escritor.add_page(origem)
    try:
        escritor.compress_identical_objects(remove_duplicates=True, remove_unreferenced=True)
    except Exception:  # noqa: BLE001 - p.ex. imagem JBIG2 sem decodificador: sai sem compactar
        pass
    saida = io.BytesIO()
    escritor.write(saida)
    return saida.getvalue()


def localizar_no_pdf(dados: bytes) -> Resultado:
    leitor = _abrir_pdf(dados)
    total = len(leitor.pages)
    marcado = paginas_por_marcador(leitor)
    origem = "marcador_do_pdf"
    if marcado is None:
        texto = _extrator(leitor)
        amostra = range(min(total, PAGINAS_DA_AMOSTRA))
        if sum(len(texto(i).strip()) for i in amostra) < TEXTO_POR_PAGINA * len(amostra):
            raise Rejeitado("sem_texto", "PDF escaneado: não há texto para localizar o TR")
        marcado = paginas_por_texto(total, texto)
        origem = "paginas_do_pdf"
    if marcado is None:
        return Resultado(
            "nao_localizado", "nenhuma página abre com o título do TR", total_paginas=total
        )
    inicio, fim, fim_por = marcado
    # Um "TR" que começa no primeiro quinto de um arquivo longo e vai até o fim é, em geral, o
    # próprio corpo do Edital com uma menção ao título: não é um recorte confiável.
    corpo_do_edital = fim_por == "fim_do_arquivo" and total >= 15 and inicio < total * 0.2
    if fim - inicio + 1 < MIN_PAGINAS_TR or (inicio == 0 and fim == total - 1) or corpo_do_edital:
        return Resultado(
            "nao_localizado",
            f"recorte implausível ({inicio + 1}-{fim + 1} de {total})",
            total_paginas=total,
        )
    return Resultado(
        "ok",
        origem=origem,
        fim_por=fim_por,
        formato="pdf",
        pagina_inicial=inicio + 1,
        pagina_final=fim + 1,
        total_paginas=total,
        conteudo=_recortar(leitor, inicio, fim),
    )


# ---------------------------------------------------------------- ZIP

_NOME_TR = re.compile(
    r"(TERMO\s*_?-?DE\s*_?-?REFER|(^|[^A-Z])ANEXO\s*_?-?(I|1)([^A-Z0-9]|$)|(^|[^A-Z])TR([^A-Z]|$))"
)
_NOME_NAO_TR = re.compile(
    r"RELACAO|ITENS|PLANILHA|MINUTA|CONTRATO|ATA\s*DE|PROPOSTA|ESTUDO\s*TEC|ETP"
)


def _pontuacao_nome(nome: str) -> int:
    base = normalizar(nome.rsplit("/", 1)[-1])
    if _NOME_NAO_TR.search(base) and "TERMO DE REFER" not in base:
        return 0
    if re.search(r"TERMO\s*_?-?DE\s*_?-?REFER", base):
        return 3
    if re.search(r"(^|[^A-Z])ANEXO\s*_?-?(I|1)([^A-Z0-9]|$)", base):
        return 2
    return 1 if _NOME_TR.search(base) else 0


def _formato(dados: bytes, nome: str) -> str:
    if dados[:4] == b"%PDF":
        return "pdf"
    if dados[:2] == b"PK":
        try:
            nomes = zipfile.ZipFile(io.BytesIO(dados)).namelist()
        except zipfile.BadZipFile:
            return "zip"  # cabeçalho PK com estrutura quebrada: localizar_no_zip rejeita
        if "word/document.xml" in nomes:
            return "docx"
        if "content.xml" in nomes and "mimetype" in nomes:
            return "odt"
        return "zip"
    if dados[:4] == b"Rar!":
        return "rar"
    if dados[:4] == b"\xd0\xcf\x11\xe0":
        return "doc"
    return ""


def _membros(dados: bytes, nivel: int, acumulado: list[int]) -> list[tuple[str, bytes]]:
    """Arquivos de dentro do ZIP (e de ZIPs aninhados), com os limites contra zip bomb."""
    try:
        zip_ = zipfile.ZipFile(io.BytesIO(dados))
    except zipfile.BadZipFile as exc:
        raise Rejeitado("falhou", "ZIP corrompido") from exc
    infos = [i for i in zip_.infolist() if not i.is_dir()]
    if len(infos) > MAX_MEMBROS_ZIP:
        raise Rejeitado("grande_demais", f"ZIP com {len(infos)} arquivos")
    saida: list[tuple[str, bytes]] = []
    for info in infos:
        if info.flag_bits & 0x1:
            raise Rejeitado("falhou", "ZIP protegido por senha")
        if info.file_size > LIMITE_ARQUIVO:
            continue
        if info.compress_size and info.file_size / info.compress_size > MAX_RAZAO_ZIP:
            raise Rejeitado("grande_demais", "ZIP com razão de compressão suspeita")
        acumulado[0] += info.file_size
        if acumulado[0] > MAX_DESCOMPRIMIDO:
            raise Rejeitado("grande_demais", "ZIP descomprime acima do limite")
        conteudo = zip_.read(info)
        if conteudo[:2] == b"PK" and _formato(conteudo, info.filename) == "zip":
            if nivel + 1 < MAX_NIVEIS_ZIP:
                saida.extend(_membros(conteudo, nivel + 1, acumulado))
            continue
        saida.append((info.filename, conteudo))
    return saida


def _limpar_pdf_inteiro(dados: bytes) -> tuple[bytes, int]:
    leitor = _abrir_pdf(dados)
    total = len(leitor.pages)
    return _recortar(leitor, 0, total - 1), total


def localizar_no_zip(dados: bytes) -> Resultado:
    membros = _membros(dados, 0, [0])
    candidatos = sorted(
        ((_pontuacao_nome(nome), nome, conteudo) for nome, conteudo in membros),
        key=lambda c: (-c[0], c[1]),
    )
    # 1. membro com nome de TR é o TR inteiro
    for pontos, nome, conteudo in candidatos:
        if pontos == 0:
            break
        formato = _formato(conteudo, nome)
        if formato == "pdf":
            try:
                limpo, paginas = _limpar_pdf_inteiro(conteudo)
            except Rejeitado:
                continue
            return Resultado(
                "ok",
                origem="membro_zip",
                fim_por="arquivo_inteiro",
                formato="pdf",
                pagina_inicial=1,
                pagina_final=paginas,
                total_paginas=paginas,
                conteudo=limpo,
            )
        if formato in ("docx", "odt"):
            return Resultado(
                "ok",
                origem="membro_zip",
                fim_por="arquivo_inteiro",
                formato=formato,
                conteudo=conteudo,
            )
    # 2. o TR está dentro de um PDF do ZIP (o Edital): procura nos PDFs, do maior para o menor
    pdfs = sorted((c for c in membros if c[1][:4] == b"%PDF"), key=lambda c: -len(c[1]))
    pior: Resultado | None = None
    for _nome, conteudo in pdfs:
        try:
            resultado = localizar_no_pdf(conteudo)
        except Rejeitado as exc:
            pior = pior or Resultado(exc.situacao, exc.motivo)
            continue
        if resultado.situacao == "ok":
            return resultado
        pior = resultado
    if pior is not None:
        return pior
    formatos = {_formato(c, n) or "desconhecido" for n, c in membros}
    return Resultado(
        "formato_nao_suportado", f"ZIP sem PDF, DOCX ou ODT legível ({', '.join(sorted(formatos))})"
    )


# ---------------------------------------------------------------- entrada


def localizar(dados: bytes) -> Resultado:
    """Ponto de entrada: o TR dentro do arquivo `dados` (PDF ou ZIP)."""
    if len(dados) > LIMITE_ARQUIVO:
        return Resultado("grande_demais", f"arquivo de {len(dados) // 1024 // 1024} MB")
    formato = _formato(dados, "")
    try:
        if formato == "pdf":
            return localizar_no_pdf(dados)
        if formato == "zip":
            return localizar_no_zip(dados)
    except Rejeitado as exc:
        return Resultado(exc.situacao, exc.motivo)
    if formato == "rar":
        return Resultado("formato_nao_suportado", "RAR")
    if formato == "doc":
        return Resultado("formato_nao_suportado", "DOC antigo")
    if formato in ("docx", "odt"):
        return Resultado("formato_nao_suportado", f"{formato.upper()} é o Edital: sem recorte")
    return Resultado("formato_nao_suportado", "formato desconhecido")


# ---------------------------------------------------------------- subprocesso

_CABECALHO = b"PNCPTR1\n"


_EVENTOS_PROIBIDOS = frozenset(
    {
        "os.mkdir", "os.rmdir", "os.remove", "os.rename", "os.truncate", "os.chmod", "os.chown",
        "os.link", "os.symlink", "os.system", "os.exec", "os.posix_spawn", "os.spawn", "os.fork",
        "os.forkpty", "subprocess.Popen", "shutil.copyfile", "shutil.rmtree", "shutil.move",
        "socket.connect", "socket.bind", "socket.getaddrinfo", "ctypes.dlopen",
    }
)  # fmt: skip
_ABRE_PARA_ESCREVER = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND


def _vigiar(evento: str, args: tuple) -> None:
    """Gancho de auditoria: o leitor só lê. Escrita, remoção, processo e rede viram erro.

    `RLIMIT_FSIZE=0` não impede criar arquivo vazio nem remover; o gancho cobre isso (o parser é
    Python puro). Não substitui uma caixa do sistema, mas fecha o que o Python alcança.
    """
    if evento in _EVENTOS_PROIBIDOS:
        raise PermissionError(f"o leitor não pode usar {evento}")
    if evento == "open":
        modo, flags = args[1], args[2]
        escreve = isinstance(flags, int) and flags & _ABRE_PARA_ESCREVER
        if escreve or (isinstance(modo, str) and set(modo) & set("wax+")):
            raise PermissionError("o leitor não pode abrir arquivo para escrita")


def _limitar_recursos() -> None:
    sys.addaudithook(_vigiar)
    resource.setrlimit(resource.RLIMIT_AS, (LIMITE_MEMORIA, LIMITE_MEMORIA))
    resource.setrlimit(resource.RLIMIT_CPU, (LIMITE_CPU, LIMITE_CPU + 5))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))  # o leitor não grava arquivo nenhum


def _principal() -> int:
    """Lê o arquivo do stdin e escreve `cabeçalho + JSON + \\n + conteúdo` no stdout."""
    _limitar_recursos()
    dados = sys.stdin.buffer.read(LIMITE_ARQUIVO + 1)
    try:
        resultado = localizar(dados)
    except MemoryError:
        resultado = Resultado("grande_demais", "memória do leitor esgotada")
    except Exception as exc:  # noqa: BLE001 - nada do arquivo derruba o processo pai
        resultado = Resultado("falhou", f"erro ao ler: {type(exc).__name__}")
    meta = {
        "situacao": resultado.situacao,
        "motivo": resultado.motivo[:300],
        "origem": resultado.origem,
        "fim_por": resultado.fim_por,
        "formato": resultado.formato,
        "pagina_inicial": resultado.pagina_inicial,
        "pagina_final": resultado.pagina_final,
        "total_paginas": resultado.total_paginas,
        "versao": VERSAO,
    }
    if len(resultado.conteudo) > LIMITE_SAIDA:
        meta.update(situacao="grande_demais", motivo="recorte acima do limite")
        resultado.conteudo = b""
    saida = sys.stdout.buffer
    saida.write(_CABECALHO + json.dumps(meta).encode() + b"\n" + resultado.conteudo)
    saida.flush()
    return 0


def executar_isolado(dados: bytes, tempo: float = LIMITE_TEMPO) -> Resultado:
    """Roda `localizar` num subprocesso com limites de memória, CPU e tempo."""
    try:
        proc = subprocess.run(
            [sys.executable, "-I", "-m", "pncp_ti.fontes.pncp_tr_leitor"],
            input=dados,
            capture_output=True,
            timeout=tempo,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return Resultado("falhou", f"leitor passou de {tempo:g} s")
    if proc.returncode != 0 or not proc.stdout.startswith(_CABECALHO):
        return Resultado("falhou", f"leitor encerrou com código {proc.returncode}")
    cabecalho, _, conteudo = proc.stdout[len(_CABECALHO) :].partition(b"\n")
    try:
        meta = json.loads(cabecalho)
        return Resultado(
            situacao=meta["situacao"] if meta["situacao"] in SITUACOES else "falhou",
            motivo=str(meta.get("motivo", "")),
            origem=str(meta.get("origem", "")),
            fim_por=str(meta.get("fim_por", "")),
            formato=str(meta.get("formato", "")),
            pagina_inicial=meta.get("pagina_inicial"),
            pagina_final=meta.get("pagina_final"),
            total_paginas=meta.get("total_paginas"),
            conteudo=conteudo,
            tamanho=len(conteudo),
        )
    except (ValueError, KeyError):
        return Resultado("falhou", "resposta do leitor ilegível")


if __name__ == "__main__":
    raise SystemExit(_principal())
