# 0048 — O TR separado do Edital: um PDF só com o Termo de Referência

- Status: aceita pelo Lucas (29/11/2026). Plano da fase R7.2 aprovado em modo plan; a decisão de
  guardar o **documento** do TR, e não o texto dele, é do Lucas.
- Continua a ADR 0047 (documentos da contratação, R7.1). Complementa as ADRs 0004, 0029, 0032 e 0039.

## Contexto

A medição da R7.1 mostrou que só 11% das compras publicam o TR como arquivo próprio no PNCP; em 85%
só há o Edital. A Lei 14.133 manda publicar o edital **com todos os anexos** (art. 54 e art. 25 §3º), e
o TR é o Anexo I: está no PNCP, mas dentro do arquivo do Edital. Os sites dos órgãos não trazem nada a
mais (o PNCP é a publicação obrigatória), então a fonte é o próprio arquivo do Edital.

Numa amostra de 40 Editais reais, o TR estava no arquivo em 33 (PDF, ou PDF dentro de ZIP). O Lucas
precisa **do TR** como documento (para ler, anexar e comparar), não de um texto extraído.

## Decisão

1. **Separar o TR do Edital e guardar um PDF só com as páginas dele** (`fontes/pncp_tr.py` e
   `pncp_tr_leitor.py`). O texto das páginas é lido apenas para localizar o início e o fim do TR e não
   é guardado. Busca no texto dos TRs, OCR e RAG (D3 e D4) ficam fora, e podem virar fases futuras.
2. **Quais compras.** As das atas vigentes (ARP e busca PNCP) que não têm TR nem Projeto Básico como
   arquivo próprio e têm Edital. O Edital original é tentado primeiro (é o que traz os anexos); se o TR
   não estiver nele, a última retificação. Duas tentativas, no máximo.
3. **Como localizar o TR** (nesta ordem): membro do ZIP com nome de TR (`termo de referência`,
   `anexo i`, `TR`; fica inteiro); marcador (outline) "Termo de Referência" do PDF, que dá o fim no
   marcador seguinte; título do TR no topo de uma página (`TERMO DE REFERÊNCIA` ou `ANEXO I - TERMO DE
   REFERÊNCIA`, em até 12 linhas, depois do timbre do órgão), com o sumário ignorado, e o fim na página
   que abre o próximo anexo ou no fim do arquivo. Um recorte de menos de 2 páginas, do arquivo inteiro
   ou que começa no primeiro quinto de um arquivo longo e vai até o fim é recusado (`nao_localizado`):
   é o corpo do Edital com uma menção ao título.
4. **O arquivo de terceiro é hostil.** O download tem limite de 50 MB. A leitura roda num
   **subprocesso** (`python -I -m pncp_ti.fontes.pncp_tr_leitor`) com limite de memória (1 GiB de
   espaço de endereço), de CPU (90 s), de tempo (120 s) e com um gancho de auditoria do Python que nega abrir arquivo para escrita, criar,
   remover ou renomear, abrir processo e usar rede (o `RLIMIT_FSIZE=0` sozinho não impede criar arquivo
   vazio). O gancho cobre o que o Python alcança; não é uma caixa de sistema (`bwrap`), que fica como
   endurecimento futuro se o leitor passar a usar código nativo. Tudo é
   feito em memória; nada é extraído para o disco (sem *zip slip*). ZIP: até 2 níveis, 100 membros,
   200 MB descomprimidos e razão de compressão máxima de 200 (*zip bomb*). PDF: até 800 páginas;
   cifrado sem senha, corrompido ou escaneado vira uma situação, não uma exceção.
5. **O PDF de saída é limpo.** Só as páginas do TR, num documento novo: sem catálogo de origem
   (`/OpenAction`, `/Names`, `/JavaScript`, `/EmbeddedFiles`) e sem `/AA` nem anotações (links,
   JavaScript, `Launch`) nas páginas copiadas. Os testes conferem a ausência de cada um deles.
6. **Onde ficam os arquivos: no disco, e não no banco.** `data/tr/<sha256>.pdf`
   (`PNCP_TI_TR_DIR`), com o nome igual ao hash do conteúdo. São ~3 GB de dados derivados e
   regeneráveis do PNCP; dentro do Postgres entrariam no backup diário e na validação de restauração.
   Por isso **não entram no backup**: se a pasta for perdida, `UPDATE pncp_tr SET versao = 0` manda
   reler tudo. A gravação é atômica (temporário + `rename`), o commit do banco vem depois dos arquivos
   e os órfãos só são apagados depois do commit.
7. **Banco (migração 0014).** `pncp_tr`, uma linha por compra avaliada (situação, como o TR foi
   achado, páginas, hash, `versao` da regra e a assinatura dos Editais), com `ON DELETE CASCADE` de
   `pncp_compras_consultadas`. `CHECK` do hash (hex de 64 caracteres) e das páginas. O `web_reader` lê
   só `v_ata_tr`: linhas `ok` de compras sem TR próprio. A fonte não entra em `v_cargas_web`.
8. **Incremental e idempotente.** Uma compra é relida quando nunca foi avaliada, quando os Editais
   dela mudaram no PNCP (retificação), quando a regra evoluiu (`VERSAO`) ou quando a leitura falhou
   (até 5 vezes, até o Edital mudar). Orçamento de 30 min por noite (`--minutos`), com 3 leituras em
   paralelo (`--leitores`; a CPU é o gargalo, não o download, que sai a no máximo 2 por segundo). Falha
   geral (mais da metade dos downloads, ou 20 seguidas) não publica nada e registra `cargas.status =
   'falhou'`; falha isolada só reagenda a compra.
9. **Web.** O TR separado é a primeira linha do cartão "Documentos da contratação" ("Termo de
   Referência · Separado do Edital · páginas X a Y de Z"), abre o PDF em nova aba e vem com a nota de
   que a separação é automática e de que vale conferir o arquivo original. Rota
   `GET /ata/{fonte}/{id}/tr`: o caminho vem do hash da view, validado como hex de 64 caracteres, nunca
   de texto da requisição; 404 se não há TR separado, se o órgão publicou o próprio TR ou se o arquivo
   sumiu do disco. Sem estilo novo (protótipo `ata-tr-separado.html`, ADR 0033).
10. **Carga diária e rodada inicial.** `pncp_tr` roda por último, depois de `pncp_arquivos`, sem nova
    tentativa; falha avisa numa frase ("a separação dos TR dos Editais não atualizou hoje"). A primeira
    leitura de ~4,6 mil Editais leva horas: uma rodada única às 00:30 (`pncp-ti-tr-ciclo.timer`, units
    de uso único no homelab, `Persistent=true`) a faz de uma vez, com 240 minutos de orçamento.

## Descartado

- **Guardar o texto e buscar nele** (plano anterior): não é o que o Lucas precisa; fica para depois.
- **PDFs no Postgres** (`bytea` ou *large objects*): incharia o backup e a restauração com dado
  regenerável.
- **Raspar o site de cada órgão**: milhares de formatos, e a lei já obriga a publicar no PNCP.
- **OCR e RAR**: o OCR pede uma biblioteca e muito CPU; o RAR, um binário externo. Entram só se a
  medição mostrar que valem.
- **Servir o Edital inteiro com âncora na página do TR**: o Lucas quer o documento do TR.

## Medição (29/11/2026, `evals/pncp_tr_20261129.md`)

Leitura de 3.195 das 4.648 compras pendentes (120 minutos, 3 leitores, contra uma cópia restaurada da
produção; relatório em `evals/pncp_tr_20261129.md`):

- **TR separado em 68,7% dos Editais lidos** (2.195 de 3.195); 27,3% sem TR localizado, 2,9% em formato
  sem suporte, 0,9% escaneados e 0,2% outros. Nenhuma falha de rede.
- Projeção para a fila inteira: cerca de 3,2 mil TR separados, o que leva as compras com o TR a um
  clique de 11% (R7.1) a **cerca de 69%** (as 623 com TR próprio mais as separadas).
- Ritmo: ~0,45 compra/s, dividindo a CPU com a carga diária; a fila inteira cabe em cerca de 3 horas,
  dentro dos 240 minutos da rodada inicial. Os PDFs separados somam 1,8 GB (mediana de 0,4 MB e 25
  páginas; 90% até 66).
- Como o TR foi achado: texto da página 1.454, ZIP 552, marcador 189. O fim veio do anexo seguinte em
  1.308, do arquivo inteiro (ZIP) em 552, do marcador em 173 e do fim do arquivo em 162 (o menos
  preciso).
- O que sobra sem TR é, sobretudo, Edital curto de pregão federal que remete o TR ao Compras.gov.br,
  além de Editais que não o trazem, RAR e escaneados.

## Consequências

- Nas atas cujo órgão só publicou o Edital, o TR passa a ficar a um clique, como PDF só com ele.
- O recorte é heurístico: pode incluir anexos que vêm logo depois do TR (o fim por `fim_do_arquivo` é o
  menos preciso) ou, raramente, errar o início. A nota na tela e o link para o arquivo original
  mantêm a conferência possível.
- Nova dependência: `pypdf` (Python puro, BSD-3), autorizada pelo Lucas. Entra no `uv.lock` com hash.
- Pasta `data/tr/` (~3 GB) a mais no disco do homelab, fora do backup.
