"""Fixed-stake sizing and daily stop-win / stop-loss calculations.

A banca inicial e o valor de cada aposta são sempre números inteiros em reais.
O resultado financeiro pode manter centavos, pois o payout pode gerar valores
fracionados.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, ROUND_DOWN

ZERO = Decimal("0")
ONE = Decimal("1")


def parse_decimal(value: str | int | float | Decimal) -> Decimal:
    """Converte valores monetários/percentuais, aceitando vírgula decimal."""
    text = str(value).strip().replace("R$", "").replace(" ", "")
    if "," in text:
        text = text.replace(".", "").replace(",", ".")
    try:
        parsed = Decimal(text)
        if not parsed.is_finite():
            raise InvalidOperation
        return parsed
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("Informe um valor numérico válido.") from exc


def parse_whole_real(value: str | int | float | Decimal, label: str = "Valor") -> Decimal:
    """Converte um valor em reais e rejeita qualquer parte decimal."""
    parsed = parse_decimal(value)
    if parsed != parsed.to_integral_value():
        raise ValueError(f"{label} deve ser um valor inteiro, sem centavos.")
    return parsed


@dataclass(frozen=True)
class BankrollStatus:
    starting_bank: Decimal
    result: Decimal
    stop_win: Decimal
    stop_loss: Decimal
    stake: Decimal
    stop_reason: str | None


def create_status(
    starting_bank: Decimal,
    result: Decimal,
    stop_win_percent: Decimal,
    stop_loss_percent: Decimal,
) -> BankrollStatus:
    starting_bank = parse_whole_real(starting_bank, "A banca inicial")
    result = parse_decimal(result)
    stop_win_percent = parse_decimal(stop_win_percent)
    stop_loss_percent = parse_decimal(stop_loss_percent)

    if starting_bank <= ZERO:
        raise ValueError("A banca inicial precisa ser maior que zero.")
    if not ZERO < stop_win_percent <= Decimal("1000"):
        raise ValueError("O stop win deve ficar entre 0 e 1000%.")
    if not ZERO < stop_loss_percent <= Decimal("100"):
        raise ValueError("O stop loss deve ficar entre 0 e 100%.")

    stop_win = starting_bank * stop_win_percent / Decimal("100")
    stop_loss = starting_bank * stop_loss_percent / Decimal("100")
    # Regra definida: cada entrada corresponde a 10% da banca inicial,
    # independentemente do percentual configurado no stop loss.
    # Exemplo: banca R$100 => entrada-base de R$10.
    stake_percent = Decimal("10")
    raw_stake = starting_bank * stake_percent / Decimal("100")
    base_stake = raw_stake.quantize(ONE, rounding=ROUND_HALF_UP)
    if base_stake < ONE:
        base_stake = ONE

    reason = None
    if result >= stop_win:
        reason = "STOP WIN"
    elif result <= -stop_loss:
        reason = "STOP LOSS"

    # A entrada é sempre inteira. Se o limite restante tiver centavos,
    # arredonda para baixo para nunca ultrapassar o stop loss.
    remaining_loss = stop_loss + result
    allowed_by_loss = remaining_loss.quantize(ONE, rounding=ROUND_DOWN)
    stake = min(base_stake, allowed_by_loss, starting_bank)
    if reason is None and stake < ONE:
        reason = "STOP LOSS (saldo restante menor que a entrada mínima)"

    return BankrollStatus(
        starting_bank=starting_bank,
        result=result,
        stop_win=stop_win,
        stop_loss=stop_loss,
        stake=max(ZERO, stake),
        stop_reason=reason,
    )


def outcome_profit(stake: Decimal, won: bool, payout_multiplier: Decimal) -> Decimal:
    stake = parse_whole_real(stake, "O valor da aposta")
    payout_multiplier = parse_decimal(payout_multiplier)
    if stake < ZERO or payout_multiplier < ZERO:
        raise ValueError("Valor de entrada e payout não podem ser negativos.")
    return stake * payout_multiplier if won else -stake
