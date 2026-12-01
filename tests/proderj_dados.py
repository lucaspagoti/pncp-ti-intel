"""Casos compartilhados pelos testes do PRODERJ (ADR 0042)."""

# Todas as grafias vistas no site e no CSV do SIGA para o mesmo número de processo.
CASOS_PROCESSO = [
    ("SEI-430002/000030/2024", "430002/30/2024"),
    ("SEI - 430002/000030/2024 - MICROSOFT", "430002/30/2024"),
    ("PROCESSO SEI nº SEI-430002/000719/2024 - STORAGE", "430002/719/2024"),
    ("430002/001509/2024", "430002/1509/2024"),
    ("SEI-430002/001112//2024", "430002/1112/2024"),
    ("SEI-430002/0001597/2024", "430002/1597/2024"),
    ("SEI - 430002 / 30 / 2024", "430002/30/2024"),
    # Espaços Unicode (QA-W10-01): SQL e Python têm de concordar, aceitando os mesmos.
    ("SEI-430002\u2003/000030/2024", "430002/30/2024"),
    ("SEI-430002\u00a0/\u00a0000030/2024", "430002/30/2024"),
    ("SEI-430002\u2009/\u300030/2024", "430002/30/2024"),
    ("SEI-430002\u2028/000030/2024", "430002/30/2024"),
    ("SEI-430002\u200b/000030/2024", None),  # espaço de largura zero não é espaço
    ("SEI-430002/\u0663\u0660/2024", None),  # dígito árabe-índico não é dígito aqui
    ("SEI - 120211/001283/2020 - AQUISIÇÃO", None),  # outro órgão
    ("430002/000000/2024", None),
    ("sem processo", None),
    ("", None),
    (None, None),
]

# Casos da chave da ata (R7.3): SIGA e PNCP escrevem o mesmo número de formas diferentes.
CASOS_CHAVE = [
    ("0005/2025/403200-01", "5/2025/403200-01"),
    ("Ata nº 0005/2025/403200-01/2025", "5/2025/403200-01"),
    ("Ata nº 0010/2025/403200-01/2026", "10/2025/403200-01"),
    ("0146/2026/294200-45/2026", "146/2026/294200-45"),
    ("0000/2025/403200-01", None),
    ("Ata 5/2025", None),
    ("sem número", None),
    ("", None),
    (None, None),
]

NODE = 1782
RAIZ = "https://www.rj.gov.br/proderj/sites/default/files/arquivos-andamento/"
# Recorte de uma página de processo do site (nomes reais) mais entradas hostis.
PAGINA_PROCESSO = f"""
<html><body><nav><a href="/proderj/licitacoes">Licitações</a>
<a href="/proderj/node/1">outra</a></nav>
<div class="field-content">
<a href="{RAIZ}TERMO%20DE%20REFERENCIA_ANEXO%20I%20E%20ANEXOS%20DO%20TR_25.pdf">TR</a>
<a href="{RAIZ}ESTUDO%20TECNICO%20PRELIMINAR_ANEXO%20II%20E%20ANEXOS%20DO%20ETP_11.pdf">ETP</a>
<a href="{RAIZ}EDITAL_59.pdf">Edital</a>
<a href="/proderj/sites/default/files/arquivos-andamento/\
Ata%20de%20Registro%20de%20Precos%20assinada.pdf">Ata</a>
<a href="{RAIZ}Orcamento%20Estimado_AnexoV_Lote%20I_9.pdf">Orçamento</a>
<a href="{RAIZ}EDITAL_59.pdf">repetido</a>
<a href="{RAIZ}MINUTA%20DA%20ATA%20DE%20REGISTRO%20DE%20PRECOS_ANEXO%20VII_12.pdf">minuta</a>
<a href="{RAIZ}Tela%20SIGA%20Edital_32.pdf">tela</a>
<a href="{RAIZ}Modelo%20de%20Proposta_AnexoIII_17.xls">modelo</a>
<a href="{RAIZ}malicioso.exe">exe</a>
<a href="{RAIZ}../../../etc/passwd.pdf">travessia</a>
<a href="https://evil.example/proderj/sites/default/files/arquivos-andamento/EDITAL.pdf">fora</a>
<a href="javascript:alert(1)">js</a>
<a href="{RAIZ}semextensao">sem extensão</a>
</div></body></html>
"""
