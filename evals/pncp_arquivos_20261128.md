# Documentos das contratações no PNCP — 28/11/2026

Medição da R7.1 (ADR 0047): em quantas compras das atas de TI vigentes (ARP e busca
PNCP) o Termo de Referência é um arquivo próprio no PNCP e em quantas ele só pode estar
dentro do Edital. Gerado por `python -m pncp_ti.fontes.pncp_arquivos_auditoria`
(só lê o banco).

- Compras: **5.541** (5.541 consultadas, 100,0%), de **19.832** atas vigentes.

## Onde está o TR

| Situação | Compras | % das compras | Atas | % das atas |
|---|---:|---:|---:|---:|
| TR como arquivo próprio | 616 | 11,1% | 2.401 | 12,1% |
| sem TR próprio, com Edital (o TR deve estar dentro dele) | 4.681 | 84,5% | 16.825 | 84,8% |
| sem TR nem Edital (só outros documentos) | 232 | 4,2% | 589 | 3,0% |
| nenhum documento publicado | 12 | 0,2% | 17 | 0,1% |
| ainda não consultada | 0 | 0,0% | 0 | 0,0% |

- ETP como arquivo próprio: 571 compras (10,3% das consultadas).
- Das compras só com Edital, 311 (6,6%) têm um Edital cujo título termina em `.zip` (piso: o título nem sempre traz a extensão).

## Tipos de documento

Compras consultadas com ao menos um documento de cada tipo.

| Tipo | Compras | % das consultadas |
|---|---:|---:|
| Edital | 5.193 | 93,7% |
| Outros Documentos | 1.568 | 28,3% |
| Termo de Referência | 616 | 11,1% |
| Estudo Técnico Preliminar | 571 | 10,3% |
| Aviso de Contratação Direta | 225 | 4,1% |
| Documento de Formalização da Demanda - DFD | 202 | 3,6% |
| Minuta de Ata de Registro de Preços | 195 | 3,5% |
| Minuta do Contrato | 173 | 3,1% |
| Ato que autoriza a Contratação Direta | 146 | 2,6% |
| Mapa de Riscos | 107 | 1,9% |
| Projeto Básico | 9 | 0,2% |
| Projeto Executivo | 9 | 0,2% |
| Termo/Ato de Homologação | 2 | 0,0% |
| Anteprojeto | 1 | 0,0% |

## Leitura

A R7.1 entrega o TR a um clique nas compras da primeira linha. Nas da segunda, o TR só
se acha abrindo o Edital: é o tamanho do ganho possível da R7.2 (baixar, abrir ZIP e
extrair o texto).
