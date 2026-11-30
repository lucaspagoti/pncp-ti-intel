#!/usr/bin/env bash
# Carga diária (ADR 0017, 0020, 0042, 0047 e 0048): SIGA RJ, links do PRODERJ, Compras ARP, busca
# PNCP, documentos das contratações no PNCP e o TR separado do Edital, cada uma independente da
# outra. Os documentos e o TR vêm por último, nessa ordem: a fila sai das atas vigentes que as outras
# acabaram de publicar, e o TR lê os Editais que a lista de documentos acabou de achar.
# SIGA, PRODERJ e busca PNCP que falham por instabilidade (saída 1) ganham uma nova tentativa depois de
# uma espera, se houver folga até o TimeoutStartSec=5h da unit (ADR 0037). O ARP não: leva mais
# de 2 h e repeti-lo estouraria a unit. Documentos e TR também não: a carga é incremental e a noite
# seguinte retoma de onde parou. Saída 2 é erro determinístico (dado ou contrato da
# API): precisa de gente, não de nova tentativa.
# Só avisa o Uptime Kuma (KUMA_PUSH_URL no .env, opcional) quando todas deram certo.
set -uo pipefail
cd "$(dirname "$0")/.."

ESPERA_NOVA_TENTATIVA=${PNCP_TI_ESPERA_NOVA_TENTATIVA:-1800}  # segundos
LIMITE_NOVA_TENTATIVA=${PNCP_TI_LIMITE_NOVA_TENTATIVA:-12600} # segundos de carga (3h30)
inicio=$SECONDS

rodar() {
    echo "== carga $1: $(date -Is)"
    uv run python -m "pncp_ti.fontes.$1"
}

status=0
instaveis=()
for fonte in siga proderj arp pncp_busca pncp_arquivos pncp_tr; do
    rodar "$fonte"
    saida=$?
    if [ "$saida" -eq 1 ] && [ "$fonte" != arp ] \
        && [ "$fonte" != pncp_arquivos ] && [ "$fonte" != pncp_tr ]; then
        echo "aviso: carga $fonte falhou (saída 1); nova tentativa no fim" >&2
        instaveis+=("$fonte")
    elif [ "$saida" -ne 0 ]; then
        echo "FALHA na carga $fonte (saída $saida)" >&2
        status=1
    fi
done

for fonte in "${instaveis[@]}"; do
    if [ $((SECONDS - inicio + ESPERA_NOVA_TENTATIVA)) -gt "$LIMITE_NOVA_TENTATIVA" ]; then
        echo "FALHA na carga $fonte (saída 1; sem tempo para nova tentativa)" >&2
        status=1
        continue
    fi
    echo "== nova tentativa de $fonte em ${ESPERA_NOVA_TENTATIVA}s"
    sleep "$ESPERA_NOVA_TENTATIVA"
    rodar "$fonte"
    saida=$?
    if [ "$saida" -ne 0 ]; then
        echo "FALHA na carga $fonte (saída $saida, depois da nova tentativa)" >&2
        status=1
    fi
done

if [ "$status" -eq 0 ] && [ -f .env ]; then
    # Lido por grep: o .env tem segredos e nunca é carregado no shell.
    url=$(grep -E '^KUMA_PUSH_URL=' .env | head -1 | cut -d= -f2- | tr -d "\"'")
    if [ -n "$url" ]; then
        curl -fsS -m 10 --retry 2 -o /dev/null "$url" || echo "aviso: ping ao Kuma falhou" >&2
    fi
fi
exit "$status"
