#!/usr/bin/env bash
# Leva a pasta state/ para a main. Uso: salvar_estado.sh URL_COM_TOKEN
# Só o agente escreve em state/, então a versão desta execução vale sobre a que estiver lá.
# Parte sempre da main mais nova, para nunca haver conflito, e tenta de novo se alguém enviar ao mesmo tempo.
set -u
url="$1"
export GIT_TERMINAL_PROMPT=0
if [ -z "$(git status --porcelain -- state)" ]; then
  echo "Histórico sem mudanças."
  exit 0
fi
mensagem="$(head -n 1 .mensagem 2>/dev/null)"
copia="$(mktemp -d)"
cp -a state/. "$copia/"
for tentativa in 1 2 3 4 5 6; do
  if git fetch --quiet --depth 1 "$url" main && git checkout --quiet --force --detach FETCH_HEAD; then
    mkdir -p state
    cp -a "$copia/." state/
    git add -- state
    if git diff --cached --quiet; then
      echo "O histórico já estava salvo."
      exit 0
    fi
    git -c user.name="agent-n7" -c user.email="agent-n7@users.noreply.github.com" \
      commit --quiet -m "${mensagem:-Atualiza histórico do agente}"
    if git push --quiet "$url" HEAD:main; then
      echo "Histórico salvo."
      exit 0
    fi
  fi
  echo "Tentativa $tentativa de salvar o histórico falhou; tentando de novo."
  sleep "${ESPERA:-$((tentativa * 5))}"
done
echo "Não consegui salvar o histórico."
exit 1
