"""O tipo de cada melhoria e o rodízio de prioridades, para os ciclos não caírem sempre no mesmo assunto."""
import collections
import re

# O primeiro que combinar com a área e o título vale. O que não combina com nenhum é correção e robustez.
THEMES = [(name, re.compile(words, re.I)) for name, words in (
    ("Documentação", r"document|readme|guia|manual do"),
    ("Testes", r"test|cobertura|\bci\b"),
    ("Desempenho", r"desempenho|performance|velocidade|r[áa]pid|cache|consumo de mem|otimiz"),
    ("Segurança", r"seguran|privacidad|credenci|senha|mascarar"),
    ("Interface", r"interface|painel|\bui\b|\bux\b|\bgui\b|experi[êe]ncia|acessib|janela|tela|usabilidade"),
    ("Integrações", r"trello|drive|notion|jira|integra|telegram|whatsapp"),
    ("Celular", r"android|\bios\b|m[óo]ve[li]|celular"))]
OTHER = "Confiabilidade"


def theme(run):
    text = f"{run.get('area') or ''} {run.get('title') or ''}"
    return next((name for name, words in THEMES if words.search(text)), OTHER)


def _committed(state, repo):
    return [r for r in state.get("runs", []) if r.get("repo") == repo and r.get("result") == "commit"]


def priority(repo_cfg, state):
    """A prioridade deste ciclo quando "focus" é uma lista: a menos trabalhada. None se "focus" for um texto só."""
    focus = repo_cfg.get("focus")
    if not isinstance(focus, list) or not focus:
        return None
    worked = collections.Counter(r.get("prioridade") for r in state.get("runs", []) if r.get("repo") == repo_cfg["repo"])
    return min(focus, key=lambda text: worked[text])


def focus_text(repo_cfg):
    focus = repo_cfg.get("focus")
    return "; ".join(focus) if isinstance(focus, list) else focus


def priority_text(repo_cfg, chosen):
    if chosen:
        return (f"- PRIORIDADE DESTE CICLO, definida pelo dono do projeto: «{chosen}». Escolha a melhoria dentro dela; "
                "as outras prioridades dele ficam para os próximos ciclos.")
    text = focus_text(repo_cfg)
    return f"- Prioridades do dono do projeto: {text}" if text else ""


def balance_text(state, repo):
    """Orientação para mudar de assunto quando um tipo de melhoria domina os últimos ciclos."""
    recent = collections.Counter(theme(r) for r in _committed(state, repo)[-30:])
    if sum(recent.values()) < 10:
        return ""
    top, times = recent.most_common(1)[0]
    if times < 0.4 * sum(recent.values()):
        return ""
    names = [*(name for name, _ in THEMES), OTHER]
    rare = sorted((n for n in names if n != top), key=lambda n: recent[n])[:3]
    return (f"- Dos últimos {sum(recent.values())} ciclos, {times} foram de {top.lower()}. Já há bastante disso: escolha "
            f"outro tipo de melhoria (por exemplo: {', '.join(rare).lower()}).\n")
