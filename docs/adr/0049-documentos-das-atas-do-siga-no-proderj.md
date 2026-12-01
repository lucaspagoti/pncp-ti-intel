# 0049 — Documentos das atas do SIGA RJ: o site do PRODERJ e a ata gêmea no PNCP

- Status: aceita pelo Lucas (30/11/2026): plano da R7.3 aprovado em modo plan, com as duas frentes
  pedidas por ele.
- Continua as ADRs 0042 (link do PRODERJ), 0047 (documentos no PNCP) e 0048 (TR separado).

## Contexto

A R7.1 e a R7.2 usam o `numero_controle_pncp`, que a ata do SIGA RJ não tem. As 25 atas vigentes do SIGA
são todas do PRODERJ, e a página de cada processo no site do órgão (`rj.gov.br/proderj/node/N`) lista os
documentos como arquivos próprios: em 44 páginas, TR em 44, ETP em 38, Edital em 38 e ata assinada em 36.
O PRODERJ também publica no PNCP (CNPJ do Estado do RJ, `42498600000171`): 17 das 25 atas já estão na
base pela busca PNCP, com o mesmo número de ata, mas nada as ligava ao SIGA.

## Decisão

1. **Documentos do site do PRODERJ.** A carga `proderj` lê a página de cada processo já casado e guarda
   só o endereço, o nome e o tipo dos arquivos (`proderj_arquivos`, presa à mesma carga, troca
   atômica). O arquivo **não é baixado**: TR e ETP já vêm separados, e o link leva ao site do órgão. Só
   entram links sob `https://www.rj.gov.br/proderj/sites/default/files/` com extensão de documento;
   o banco recusa outras URLs (`CHECK`). Até 200 arquivos por processo.
2. **Tipo pelo começo do nome** (depois de `SEI 123`, `ANEXO II` e `NOVO`): Termo de Referência, Estudo
   Técnico Preliminar, Edital, Ata de Registro de Preços assinada; o resto é "Documento". Minuta, tela do
   SIGA, recibo, publicação, extrato e respostas nunca fazem o papel do documento principal; uma planilha
   "do TR" também não. O nome é texto de terceiro: só casa padrões fixos e sai com autoescape.
3. **Falhas.** Página que falha fica sem documentos; mais da metade falhando é erro `rede` (nada é
   trocado); nenhuma página com arquivo é erro `contrato`. Pausa de 0,7 s entre páginas.
4. **A ata gêmea no PNCP.** `ata_numero_chave()` (SQL, com a mesma regra de `chave_da_ata` em Python)
   reduz `0005/2025/403200-01` e `Ata nº 0005/2025/403200-01/2025` a `5/2025/403200-01`;
   `v_ata_gemea_pncp` casa a ata do SIGA com a do PNCP do CNPJ do Estado do RJ que já está na base. A
   ata do SIGA ganha o atalho "Mesma ata no PNCP", onde ficam o TR separado e a lista do PNCP.
5. **Web.** Cartão "Documentos da contratação" também nas atas do SIGA, com TR, ETP, Edital e a ata
   assinada primeiro e o resto recolhido. Sem CSS novo (`ata-siga-documentos.html`, ADR 0033).
6. **Banco (migração 0015).** `proderj_arquivos`, `v_ata_proderj_arquivos` e `v_ata_gemea_pncp`
   (`web_reader` e `ingest` leem as views; só `ingest` a tabela).

## Descartado

- **Buscar no PNCP a ata gêmea que não está na base.** Traria mais uma ata duplicada para a lista, o
  oposto do que se quer; as 8 sem par ficam só com os documentos do PRODERJ.
- **Baixar e guardar os PDFs do PRODERJ**: não há o que separar, e o link já abre o arquivo.
- **Resolver a duplicidade SIGA×PNCP na lista**: some uma linha que o Lucas vê; fica para decisão dele.

## Medição (30/11/2026, `evals/proderj_docs_20261130.md`)

Carga real contra cópia restaurada da produção: 44 páginas, 2.691 documentos. Das 25 atas do SIGA:
TR 25 (100%), ETP 25 (100%), Edital 25 (100%), ata assinada 22 (88%) e ata gêmea no PNCP 17 (68%).

## Consequências

- As 25 atas do PRODERJ no SIGA passam a ter o TR e o ETP a um clique; os arquivos ficam no site do
  órgão, então um link pode quebrar se o PRODERJ os mover.
- A carga do PRODERJ passa a demorar cerca de um minuto a mais (uma requisição por processo).
- Se o site mudar a marcação, a carga falha com `contrato` e os documentos anteriores seguem no ar.
