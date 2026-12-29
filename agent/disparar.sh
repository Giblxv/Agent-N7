#!/usr/bin/env bash
# Dispara a próxima execução do agente. Uso: disparar.sh DONO/REPOSITORIO
# O agendamento do GitHub falha às vezes: se este disparo se perdesse numa queda, o agente ficaria parado.
set -u
for espera in 30 60 120 240 480 0; do
  if gh api -X POST "repos/$1/actions/workflows/agent.yml/dispatches" -f ref=main; then
    echo "Próxima execução disparada."
    exit 0
  fi
  [ "$espera" -gt 0 ] && echo "Não consegui disparar; tento de novo em $espera s." && sleep "$espera"
done
echo "::error title=Agente parado::Não consegui disparar a próxima execução. Se o agente não voltar sozinho em algumas horas, use Run workflow."
exit 1
