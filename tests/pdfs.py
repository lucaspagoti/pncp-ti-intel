"""PDFs sintéticos para os testes do recorte do TR (R7.2): texto real, sem dependência extra."""

from __future__ import annotations

import io
import zipfile

from pypdf import PdfReader, PdfWriter


def _escapar(texto: str) -> bytes:
    return (
        texto.encode("latin-1", "replace")
        .replace(b"\\", b"\\\\")
        .replace(b"(", b"\\(")
        .replace(b")", b"\\)")
    )


def pdf(paginas: list[list[str]]) -> bytes:
    """PDF com uma página por item; cada item é a lista de linhas de texto da página."""
    objetos: list[bytes] = []
    n = len(paginas)
    objetos.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    filhos = " ".join(f"{3 + 2 * i} 0 R" for i in range(n))
    objetos.append(f"<< /Type /Pages /Kids [{filhos}] /Count {n} >>".encode())
    for i, linhas in enumerate(paginas):
        pagina, conteudo = 3 + 2 * i, 4 + 2 * i
        objetos.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents {conteudo} 0 R "
            f"/Resources << /Font << /F1 {3 + 2 * n} 0 R >> >> >>".encode()
        )
        partes = [b"BT /F1 12 Tf 14 TL 56 780 Td"]
        for linha in linhas:
            partes.append(b"(" + _escapar(linha) + b") Tj T*")
        partes.append(b"ET")
        fluxo = b"\n".join(partes)
        objetos.append(b"<< /Length %d >>\nstream\n" % len(fluxo) + fluxo + b"\nendstream")
        assert pagina == 3 + 2 * i
    objetos.append(
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"
    )
    saida = bytearray(b"%PDF-1.4\n")
    posicoes = []
    for numero, corpo in enumerate(objetos, start=1):
        posicoes.append(len(saida))
        saida += b"%d 0 obj\n" % numero + corpo + b"\nendobj\n"
    xref = len(saida)
    saida += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objetos) + 1)
    for pos in posicoes:
        saida += b"%010d 00000 n \n" % pos
    saida += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objetos) + 1,
        xref,
    )
    return bytes(saida)


def pagina(*linhas: str) -> list[str]:
    return list(linhas)


def edital(com_marcadores: bool = False) -> bytes:
    """Edital de 12 páginas: corpo 1-3, sumário falso 4, TR (Anexo I) 6-9, Anexo II 10-12."""
    corpo = [
        pagina("EDITAL DE PREGAO ELETRONICO 10/2026", f"Clausula {i} do edital") for i in range(3)
    ]
    sumario = pagina(
        "SUMARIO",
        "ANEXO I - TERMO DE REFERENCIA ........ 6",
        "ANEXO II - MINUTA DO CONTRATO ........ 10",
    )
    texto = [
        *corpo,
        sumario,
        pagina("Disposicoes finais", "Veja o Termo de Referencia no anexo"),
        pagina("ANEXO I - TERMO DE REFERÊNCIA", "1. Objeto: notebooks"),
        pagina("2. Especificacao tecnica", "Processador de 8 nucleos"),
        pagina("3. Prazo de entrega", "30 dias"),
        pagina("4. Obrigacoes da contratada", "Garantia de 36 meses"),
        pagina("ANEXO II - MINUTA DO CONTRATO", "Clausula primeira"),
        pagina("Clausula segunda", "Foro"),
        pagina("Assinaturas"),
    ]
    dados = pdf(texto)
    if not com_marcadores:
        return dados
    leitor = PdfReader(io.BytesIO(dados))
    escritor = PdfWriter(clone_from=leitor)
    escritor.add_outline_item(title="Edital", page_number=0)
    escritor.add_outline_item(title="Termo de Referência", page_number=5)
    escritor.add_outline_item(title="Minuta do Contrato", page_number=9)
    saida = io.BytesIO()
    escritor.write(saida)
    return saida.getvalue()


def zip_de(membros: dict[str, bytes], comprimir: int = zipfile.ZIP_DEFLATED) -> bytes:
    saida = io.BytesIO()
    with zipfile.ZipFile(saida, "w", comprimir) as z:
        for nome, conteudo in membros.items():
            z.writestr(nome, conteudo)
    return saida.getvalue()
