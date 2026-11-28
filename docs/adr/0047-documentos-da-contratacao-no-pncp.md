# 0047 — Documentos da contratação no PNCP (TR, ETP e Edital) na página da ata

- Status: aceita pelo Lucas (28/11/2026). Fase R7.1 aprovada em plano; a posição do cartão foi escolhida
  num comparador sobre o protótipo (opção A, logo após o resumo).
- Retoma o uso nº 4 do PLANO ("Referência de TR/ETP pelos anexos") e as ADRs 0007 e 0015.
  Complementa as ADRs 0004, 0016, 0032, 0039 e 0042.

## Contexto

O Lucas usa a base para adesão e pesquisa de preços, e o TR é o que diz se a ata serve: especificação,
modelo de execução, garantia. Hoje a página da ata só leva à página dela no portal de origem; achar o
TR exige ir ao PNCP, abrir a contratação e procurar entre os arquivos.

Levantamento de 28/11/2026, com os dados reais:

- As 19.832 atas vigentes do ARP e da busca PNCP têm `numero_controle_pncp`
  (`CNPJ-1-SEQCOMPRA/ANO-SEQATA`), que aponta para a compra de origem: são **5.541 compras**. As 25 do
  SIGA RJ não têm número de controle PNCP.
- A API pública de arquivos do PNCP (`/api/pncp/v1/orgaos/{cnpj}/compras/{ano}/{seq}/arquivos`, sem
  chave) lista os documentos de cada compra com tipo, título, data e URL de download. O `compras-mcp` já
  conhece o endpoint (`compras_pncp_contratacao_arquivos`) e tem o cliente (`PNCPClient`).
- Numa amostra de 30 compras, 23 só publicaram o Edital; 3 trazem o TR como arquivo próprio e 1 traz o
  ETP. Na maioria, o TR é anexo do Edital, que vem em PDF, DOC ou ZIP.

## Decisão

1. **Fonte nova `pncp_arquivos`** (`fontes/pncp_arquivos.py`): uma consulta por compra das atas
   vigentes, pelo `PNCPClient` do `compras-mcp` (ADR 0004), com timeout de 30 s e 2 novas tentativas em
   timeout, 5xx e 429. Guarda **só metadados** (tipo, título, data, URL). Nenhum arquivo é baixado.
   Documento com `statusAtivo: false` (removido pelo órgão) fica de fora. Compra sem documento
   responde 204 (sem corpo), que o cliente do `compras-mcp` lê como "resposta não JSON": a carga
   confirma o 204 numa segunda chamada e grava a compra sem documentos (12 casos no primeiro ciclo).
   404 também vale como compra sem documento.
2. **Incremental, com orçamento de tempo.** São ~5,5 mil requisições; a carga consulta primeiro as
   compras nunca consultadas, depois as que falharam e por fim as consultadas há mais de 30 dias, até
   acabar o orçamento (`--minutos`, padrão 20), com 0,5 s entre consultas (~2 req/s). O estado de cada
   compra fica em `pncp_compras_consultadas`, como a varredura do ARP (ADR 0025).
3. **Publicação atômica por execução.** Tudo o que a execução leu é gravado numa transação só, no fim.
   Não publica nada se: a resposta muda de formato (`contrato`: não é lista, documento sem
   `sequencialDocumento`, `url` ou `tipoDocumentoNome`, ou URL fora de `https://pncp.gov.br/pncp-api/`);
   mais da metade das consultas falha; ou 20 falham seguidas (`rede`). Falha isolada só reagenda a
   compra e preserva os documentos que ela já tinha. Compras cujas atas saíram da base são apagadas.
4. **Carga diária.** `scripts/carga_diaria.sh` roda `pncp_arquivos` por último, porque a fila sai das
   atas que as outras fontes acabaram de publicar. Sem nova tentativa no fim (como o ARP): a noite
   seguinte retoma. Falha avisa numa frase ("a lista de documentos do PNCP não atualizou hoje", ADR
   0032). Não entra no alerta de dado velho nem no rodapé "Dados de" (`v_cargas_web`): documento não
   é dado de ata.
5. **Banco (migração 0013).** `pncp_compra(controle)` tem a mesma regra de `compra_do_controle` em
   Python (os testes comparam as duas). `pncp_arquivos` tem `CHECK` na URL. O `web_reader` lê só
   `v_ata_compra` (compra da ata, se já foi consultada e quantos documentos tem) e `v_ata_arquivos`
   (documentos, com `ordem`: TR ou Projeto Básico, que faz o papel dele; ETP; Edital; demais).
6. **Web.** Cartão "Documentos da contratação" no detalhe das atas do ARP e da busca PNCP: TR, ETP e
   Edital primeiro, com tipo, título e data; os demais recolhidos em "Ver mais N documentos" (o mesmo
   `details` da especificação do item); "Ver a contratação no PNCP"
   (`pncp.gov.br/app/editais/{cnpj}/{ano}/{seq}`). Sem TR à parte, a nota "Ele costuma vir como anexo
   do Edital". Compra ainda não consultada: nota e o link do PNCP. Links com `target="_blank"` e
   `rel="noopener noreferrer"`; o filtro `url_pncp_arquivo` só aceita a API de arquivos do PNCP. Sem
   TR nem Edital (contratação direta, por exemplo), a nota diz isso em vez de apontar para o Edital.
   A tela lista até 200 documentos e, se a compra tiver mais (2 no primeiro ciclo, a maior com 299),
   mostra o total e avisa que os demais estão no PNCP. Só
   tokens existentes. Posição: logo após o resumo, antes dos itens (opção A). Descartadas no comparador:
   B (o mesmo cartão depois dos itens: em ata com dezenas de itens o TR ficava lá embaixo), C (botões
   no topo: a barra já tem até três botões e não cabem Edital, retificações e demais), D (linha de
   links no resumo: sem data nem arquivo e com alvos pequenos no toque) e E (trecho do TR e busca no
   texto, que depende da R7.2).

## Medição (28/11/2026, `evals/pncp_arquivos_20261128.md`)

Primeiro ciclo completo contra uma cópia restaurada da produção: 5.541 compras em 50 minutos, 19.642
documentos. O TR é arquivo próprio em **11,1% das compras (12,1% das atas)**; em **84,5% (84,8% das
atas)** só há Edital, e o TR, se existir, está dentro dele; 4,2% não têm TR nem Edital; 0,2% não têm
documento. O ETP é arquivo próprio em 10,3%. Ao menos 6,6% dos Editais sem TR à parte são ZIP.

## Fora desta decisão (R7.2, depois da medição)

Baixar os arquivos, abrir ZIPs, extrair o texto do TR de dentro do Edital e buscar nesse texto. Isso
exige biblioteca nova de extração (autorização do Lucas), limites de tamanho e de ZIP, e não faz OCR.
O índice vetorial e modelos locais (D3 e D4) continuam adiados: a busca, se vier, é full-text no
Postgres. A medição da R7.1 (`evals/pncp_arquivos_<data>.md`) é que decide se vale.

## Consequências

- O TR fica a um clique quando o órgão o publicou à parte; nos demais casos, o Edital que o contém.
- Título e tipo são texto de terceiros: só autoescape; a URL é validada no banco e na tela.
- O primeiro ciclo das ~5,5 mil compras leva algumas noites com 20 min por noite (ou uma execução
  manual de ~50 min); até lá, a ata mostra "Ainda não consultamos".
- Se o PNCP mudar o formato, a carga falha com `contrato`, avisa e os documentos anteriores ficam.
