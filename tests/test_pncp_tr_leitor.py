"""Localização e recorte do TR dentro do Edital (R7.2, ADR 0048)."""

from __future__ import annotations

import io
import subprocess
import sys
import zipfile

import pytest
from pdfs import edital, pagina, pdf, zip_de
from pypdf import PdfReader, PdfWriter

from pncp_ti.fontes import pncp_tr_leitor as leitor


def texto_das_paginas(conteudo: bytes) -> list[str]:
    return [p.extract_text() or "" for p in PdfReader(io.BytesIO(conteudo)).pages]


def test_recorta_o_anexo_i_pelo_texto_e_ignora_sumario_e_menções():
    r = leitor.localizar(edital())
    assert r.situacao == "ok" and r.origem == "paginas_do_pdf" and r.formato == "pdf"
    assert (r.pagina_inicial, r.pagina_final, r.total_paginas) == (6, 9, 12)
    paginas = texto_das_paginas(r.conteudo)
    assert len(paginas) == 4
    assert "Objeto: notebooks" in paginas[0] and "Garantia de 36 meses" in paginas[-1]
    assert not any("MINUTA DO CONTRATO" in p for p in paginas)


def test_usa_os_marcadores_do_pdf_quando_existem():
    r = leitor.localizar(edital(com_marcadores=True))
    assert r.situacao == "ok" and r.origem == "marcador_do_pdf"
    assert (r.pagina_inicial, r.pagina_final) == (6, 9)


def test_titulo_sem_numero_de_anexo_e_titulo_em_duas_linhas():
    dados = pdf(
        [
            pagina("Edital"),
            pagina("Clausulas"),
            pagina("ANEXO I", "TERMO DE REFERENCIA", "1. Objeto"),
            pagina("2. Especificacao"),
            pagina("ANEXO II", "Minuta"),
        ]
    )
    r = leitor.localizar(dados)
    assert r.situacao == "ok" and (r.pagina_inicial, r.pagina_final) == (3, 4)


def test_tr_vai_ate_o_fim_quando_nao_ha_outro_anexo():
    dados = pdf(
        [pagina("Edital"), pagina("Clausulas"), pagina("TERMO DE REFERENCIA"), pagina("Objeto")]
    )
    r = leitor.localizar(dados)
    assert r.situacao == "ok" and (r.pagina_inicial, r.pagina_final) == (3, 4)


def test_edital_sem_tr_nao_e_localizado():
    r = leitor.localizar(pdf([pagina("Edital"), pagina("Clausula 1"), pagina("Clausula 2")]))
    assert r.situacao == "nao_localizado" and not r.conteudo


def test_pdf_inteiro_igual_ao_tr_nao_vira_recorte():
    """Um PDF que já começa no TR e vai até o fim não foi separado de nada."""
    dados = pdf([pagina("TERMO DE REFERENCIA", "Objeto"), pagina("Mais"), pagina("Fim")])
    assert leitor.localizar(dados).situacao == "nao_localizado"


def test_recorte_de_uma_pagina_so_e_implausivel():
    dados = pdf(
        [pagina("Edital"), pagina("ANEXO I - TERMO DE REFERENCIA"), pagina("ANEXO II - Minuta")]
    )
    assert leitor.localizar(dados).situacao == "nao_localizado"


def test_pdf_escaneado_vira_sem_texto():
    escritor = PdfWriter()
    for _ in range(5):
        escritor.add_blank_page(595, 842)
    saida = io.BytesIO()
    escritor.write(saida)
    r = leitor.localizar(saida.getvalue())
    assert r.situacao == "sem_texto" and not r.conteudo


def test_pdf_com_senha_e_corrompido_viram_falha():
    escritor = PdfWriter(clone_from=PdfReader(io.BytesIO(edital())))
    escritor.encrypt("segredo")
    saida = io.BytesIO()
    escritor.write(saida)
    assert leitor.localizar(saida.getvalue()).situacao == "falhou"
    assert leitor.localizar(b"%PDF-1.4\nlixo sem estrutura").situacao == "falhou"


def test_formatos_sem_suporte():
    assert leitor.localizar(b"Rar!\x1a\x07\x01\x00resto").situacao == "formato_nao_suportado"
    assert leitor.localizar(b"\xd0\xcf\x11\xe0.....").situacao == "formato_nao_suportado"
    assert leitor.localizar(b"<html>").situacao == "formato_nao_suportado"


def test_arquivo_grande_demais(monkeypatch):
    monkeypatch.setattr(leitor, "LIMITE_ARQUIVO", 100)
    assert leitor.localizar(b"%PDF" + b"0" * 200).situacao == "grande_demais"


def test_pdf_de_saida_nao_leva_acoes_nem_anexos_nem_anotacoes():
    base = PdfReader(io.BytesIO(edital()))
    escritor = PdfWriter(clone_from=base)
    from pypdf.actions import JavaScript

    escritor.add_open_action(JavaScript("app.alert('x')"))
    escritor.add_attachment("segredo.txt", b"dados")
    escritor.open_destination = None
    from pypdf.annotations import Link

    escritor.add_annotation(page_number=7, annotation=Link(rect=(0, 0, 50, 50), url="http://x"))
    saida = io.BytesIO()
    escritor.write(saida)
    entrada = saida.getvalue()
    assert b"/JavaScript" in entrada and b"/EmbeddedFile" in entrada

    r = leitor.localizar(entrada)
    assert r.situacao == "ok"
    for proibido in (
        b"/JavaScript",
        b"/JS",
        b"/EmbeddedFile",
        b"/OpenAction",
        b"/Launch",
        b"/Annots",
    ):
        assert proibido not in r.conteudo, proibido


# ---------------------------------------------------------------- ZIP


def test_zip_com_membro_de_tr_usa_o_membro_inteiro():
    tr = pdf([pagina("Qualquer coisa"), pagina("outra pagina")])
    dados = zip_de(
        {
            "01. edital.pdf": edital(),
            "02. anexo i - termo de referencia.pdf": tr,
            "RelacaoItens1234.pdf": pdf([pagina("itens")]),
        }
    )
    r = leitor.localizar(dados)
    assert r.situacao == "ok" and r.origem == "membro_zip" and r.formato == "pdf"
    assert (r.pagina_inicial, r.pagina_final, r.total_paginas) == (1, 2, 2)


def test_zip_sem_membro_de_tr_procura_dentro_do_edital():
    r = leitor.localizar(zip_de({"Edital.pdf": edital(), "RelacaoItens1.pdf": pdf([pagina("x")])}))
    assert r.situacao == "ok" and r.origem == "paginas_do_pdf"
    assert (r.pagina_inicial, r.pagina_final) == (6, 9)


def test_zip_dentro_de_zip_ate_dois_niveis():
    interno = zip_de({"Edital.pdf": edital()})
    assert leitor.localizar(zip_de({"pacote.zip": interno})).situacao == "ok"
    fundo = zip_de({"a.zip": zip_de({"b.zip": zip_de({"Edital.pdf": edital()})})})
    assert leitor.localizar(fundo).situacao == "formato_nao_suportado"


def test_zip_docx_como_tr_e_guardado_como_esta():
    docx = zip_de({"word/document.xml": b"<w:document/>", "[Content_Types].xml": b"<x/>"})
    r = leitor.localizar(zip_de({"Termo de Referencia.docx": docx, "Edital.pdf": edital()}))
    assert r.situacao == "ok" and r.formato == "docx" and r.conteudo == docx


def test_zip_so_com_rar_e_formato_nao_suportado():
    r = leitor.localizar(zip_de({"Edital.rar": b"Rar!\x1a\x07\x01\x00resto"}))
    assert r.situacao == "formato_nao_suportado"


def test_zip_bomb_pela_razao_de_compressao_e_pelo_tamanho(monkeypatch):
    bomba = zip_de({"Edital.pdf": b"%PDF-1.4\n" + b"\0" * (30 * 1024 * 1024)})
    assert leitor.localizar(bomba).situacao == "grande_demais"
    monkeypatch.setattr(leitor, "MAX_RAZAO_ZIP", 10_000_000)
    monkeypatch.setattr(leitor, "MAX_DESCOMPRIMIDO", 1024)
    assert leitor.localizar(bomba).situacao == "grande_demais"


def test_zip_com_muitos_membros_e_com_senha():
    muitos = zip_de({f"{i}.txt": b"x" for i in range(leitor.MAX_MEMBROS_ZIP + 1)})
    assert leitor.localizar(muitos).situacao == "grande_demais"
    assert leitor.localizar(b"PK\x03\x04quebrado").situacao == "falhou"


def test_nome_de_membro_com_caminho_perigoso_nao_toca_o_disco(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    saida = io.BytesIO()
    with zipfile.ZipFile(saida, "w") as z:
        z.writestr("../../etc/passwd", b"x")
        z.writestr("Edital.pdf", edital())
    r = leitor.localizar(saida.getvalue())
    assert r.situacao == "ok" and not list(tmp_path.iterdir())


# ---------------------------------------------------------------- subprocesso


def test_subprocesso_devolve_o_mesmo_resultado():
    r = leitor.executar_isolado(edital())
    assert r.situacao == "ok" and (r.pagina_inicial, r.pagina_final) == (6, 9)
    assert len(texto_das_paginas(r.conteudo)) == 4


def test_subprocesso_nao_derruba_o_pai_com_arquivo_hostil():
    assert leitor.executar_isolado(b"%PDF-1.4\n" + b"\xff" * 5000).situacao == "falhou"


def test_subprocesso_respeita_o_limite_de_tempo(monkeypatch):
    r = leitor.executar_isolado(edital(), tempo=0.01)
    assert r.situacao == "falhou" and "passou de" in r.motivo


@pytest.mark.parametrize("dados", [b"", b"x", b"PK"])
def test_entradas_minimas_nao_quebram(dados):
    assert leitor.localizar(dados).situacao in leitor.SITUACOES


def test_pdf_de_saida_nao_leva_arquivo_associado_da_pagina():
    from pypdf.generic import ArrayObject, NameObject

    escritor = PdfWriter(clone_from=PdfReader(io.BytesIO(edital())))
    escritor.add_attachment("segredo.txt", b"dados-do-anexo-hostil")
    ref = escritor._root_object["/Names"]["/EmbeddedFiles"]["/Names"][1]
    escritor.pages[7][NameObject("/AF")] = ArrayObject([ref])
    saida = io.BytesIO()
    escritor.write(saida)
    assert b"/AF" in saida.getvalue()

    r = leitor.localizar(saida.getvalue())
    assert r.situacao == "ok"
    assert b"/AF" not in r.conteudo and b"dados-do-anexo-hostil" not in r.conteudo


def test_subprocesso_nao_cria_nem_remove_arquivos(tmp_path):
    alvo = tmp_path / "vazio"
    existente = tmp_path / "existe"
    existente.write_text("x")
    codigo = (
        "import sys, pathlib\n"
        "from pncp_ti.fontes import pncp_tr_leitor as l\n"
        "l._limitar_recursos()\n"
        "r = []\n"
        "for f in (lambda: pathlib.Path(sys.argv[1]).touch(),\n"
        "          lambda: open(sys.argv[1], 'w'),\n"
        "          lambda: pathlib.Path(sys.argv[2]).unlink(),\n"
        "          lambda: pathlib.Path(sys.argv[2]).rename(sys.argv[1]),\n"
        "          lambda: __import__('subprocess').run(['true'])):\n"
        "    try:\n"
        "        f(); r.append('ok')\n"
        "    except PermissionError:\n"
        "        r.append('negado')\n"
        "print(' '.join(r)); print(open(sys.argv[2]).read())\n"
    )
    saida = subprocess.run(
        [sys.executable, "-I", "-c", codigo, str(alvo), str(existente)],
        capture_output=True, text=True, timeout=60, check=True,
    )  # fmt: skip
    assert saida.stdout.split("\n")[0] == "negado negado negado negado negado"
    assert not alvo.exists() and existente.read_text() == "x"
