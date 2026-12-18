"""Estratégia de transições numéricas com janela móvel de 60 resultados.

Regras:
- Analisa os últimos 60 resultados da janela ativa.
- Reinicia a janela ao iniciar uma sessão de análise e a cada 2 horas.
- Não reinicia por blocos de horário.
- Verifica continuidades na sequência original antes de filtrar candidatos.
- Mantém no máximo 4 repetições consecutivas da mesma transição.
- Número único: mínimo de 3 ocorrências e confiança de 65%.
- Empate: mínimo de 2 ocorrências por candidato.
- Em empate, mantém os dois maiores números entre os líderes.
- Não envia sinal se os dois candidatos tiverem cores diferentes.
- Escolhe apenas UM número para o Telegram.
- Nos últimos 10 resultados, prioriza o candidato mais frequente.
- Em igualdade, escolhe o maior número.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass


@dataclass(frozen=True)
class Signal:
    origin: int
    candidates: tuple[int, ...]
    color: str
    confidence: float
    transitions_used: int


def color_for_number(number: int) -> str:
    if not 1 <= int(number) <= 12:
        raise ValueError("O número precisa estar entre 1 e 12.")
    return "AZUL" if number % 2 == 0 else "VERMELHO"


def _trim_long_continuities(
    transitions: list[tuple[int, int]],
    max_continuity: int,
) -> list[tuple[int, int]]:
    """Mantém somente as N transições mais recentes de cada bloco consecutivo igual."""
    if max_continuity <= 0:
        return transitions

    kept: list[tuple[int, int]] = []
    index = 0

    while index < len(transitions):
        end = index + 1
        while end < len(transitions) and transitions[end] == transitions[index]:
            end += 1

        kept.extend(transitions[index:end][-max_continuity:])
        index = end

    return kept


def analyze_transitions(
    numbers: list[int],
    *,
    window: int = 60,
    minimum_occurrences: int = 3,
    minimum_tie_occurrences: int = 2,
    minimum_confidence: float = 65.0,
    max_continuity: int = 4,
    recent_window: int = 10,
) -> Signal | None:
    """Retorna uma previsão somente quando todas as regras da estratégia permitem.

    Histórico ordenado do mais antigo para o mais recente.
    Em empate válido, candidates contém somente o número escolhido para envio.
    """
    clean: list[int] = []
    for value in numbers:
        try:
            number = int(value)
        except (TypeError, ValueError):
            continue
        if 1 <= number <= 12:
            clean.append(number)

    if len(clean) < 2 or window < 2:
        return None

    origin = clean[-1]
    recent = clean[-window:]

    # Cria a sequência COMPLETA de transições antes de qualquer filtro.
    transitions = [
        (recent[index], recent[index + 1])
        for index in range(len(recent) - 1)
    ]

    # Remove continuidades antigas na sequência original.
    transitions = _trim_long_continuities(transitions, max_continuity)

    # Somente depois filtra transições que partem do número atual.
    candidate_transitions = [
        (source, destination)
        for source, destination in transitions
        if source == origin
    ]
    if not candidate_transitions:
        return None

    counts = Counter(destination for _, destination in candidate_transitions)
    highest = max(counts.values())
    leaders = [
        number for number, quantity in counts.items()
        if quantity == highest
    ]

    tied = len(leaders) > 1
    confidence = highest / len(candidate_transitions) * 100

    if tied:
        valid_leaders = [
            number for number in leaders
            if counts[number] >= minimum_tie_occurrences
        ]
        if len(valid_leaders) < 2:
            return None

        # Os dois maiores números entre os líderes.
        tie_candidates = sorted(valid_leaders, reverse=True)[:2]

        # Bloqueia empate entre cores diferentes.
        if color_for_number(tie_candidates[0]) != color_for_number(tie_candidates[1]):
            return None

        recent_frequency = Counter(clean[-recent_window:])
        chosen = max(
            tie_candidates,
            key=lambda number: (recent_frequency.get(number, 0), number),
        )
    else:
        chosen = leaders[0]
        if counts[chosen] < minimum_occurrences:
            return None
        if confidence < minimum_confidence:
            return None

    return Signal(
        origin=origin,
        candidates=(chosen,),
        color=color_for_number(chosen),
        confidence=confidence,
        transitions_used=len(candidate_transitions),
    )
