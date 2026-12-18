"""Rate-limited reader for the game-results endpoint supplied by the user."""

from __future__ import annotations

import logging
import re
import threading
import time
from datetime import datetime, timezone
from typing import Any

import requests

from database import Database

logger = logging.getLogger(__name__)


IMAGE_NUMBER_BY_CODE = {
    # VERMELHO - 1
    "EA66C06C1E1C05FA9F1AA39D98DC5BC1": 1,
    "3A170A9FE4F47EFA37D23AD521B9098E": 1,
    "98C6F2C2287F4C73CEA3D40AE7EC3FF2": 1,
    "13CEE27A2BD93915479F049378CFFDD3": 1,

    # VERMELHO - 3
    "C9E6E7B69F98F516A54CFE2C9E25FB3F": 3,
    "B7B2D5A8D1B4D64F0E89E293D4AC08EB": 3,
    "B772D43B49BB57B596D0343C33BCFFEC": 3,
    "7866CC7FB5A03C016EFD4D506A451850": 3,

    # VERMELHO - 5
    "19A1DE167122A18AF369C749F4E40A48": 5,
    "60274C1AC606DDDFAB591309CB5ACE78": 5,
    "DCA19FFA163054FEEF33432FAD5F9833": 5,
    "0DD954EA204F19A1B391B7828491927B": 5,

    # VERMELHO - 7
    "A514839C4971406FF865A3F340E4EA36": 7,
    "D742FFBECE435C9076FBA5F244396CF8": 7,
    "6AB5DBC886D46770A86E6CC0BE54A9D1": 7,
    "D5AC5A27C34EBFD7A1DBD16D5B99EDFB": 7,

    # VERMELHO - 9
    "B00BDAF8D970B7DF664953F63A698374": 9,
    "5A0B7222F0C5F9A7D569039911132B40": 9,
    "435C44C266BC0C05F7B6F48E7A454F1C": 9,
    "A4385FDA98A439AEDE464B18924ABAEA": 9,

    # VERMELHO - 11
    "421D13C7ECD67604CEDBE44F88DD1F61": 11,
    "DD7650909D02EA03DD155714A731FEF3": 11,
    "A12F16C644039099699332E247F11EC0": 11,
    "4D6237DF5AB8CC9E1268B8086182979D": 11,

    # AZUL - 2
    "8FBDBF5573B18FAE93736180F8D0197A": 2,
    "620726CCE3CBC8C574E5889CB404DA8C": 2,
    "3C46A0407BE60A1F00731AB8E9575DF2": 2,
    "C22C60349630D688CEF20A3FD708AD87": 2,

    # AZUL - 4
    "74BDEFAB9757A081606B181AC29F1DB2": 4,
    "6B5DFCF1F44C9D485DDA1902AC33C0A9": 4,
    "2F5BB7747EFDA0546636FB385A3FA593": 4,
    "4864DAFB55D05D74897FDCE5DEE7FD22": 4,

    # AZUL - 6
    "0299C06AED970473AE41D986B308CD09": 6,
    "A5CB00D7C8FFFE5FB2C79C540A54817A": 6,
    "17380DDB842E984302034E1BB66C24E4": 6,
    "FAE594628F003E7D8250252BAA6A83B2": 6,

    # AZUL - 8
    "9634715CA7E046CDD0FC857CDC38DCB6": 8,
    "1701CF909C49835D0C793C7A7EF82A5D": 8,
    "1981E4A762B39858DC33F9EA28ED065A": 8,
    "F2A057FC73359A2781F0FD48F63D6FDE": 8,

    # AZUL - 10
    "09E25C12765906F32FEFCA6A9F366E15": 10,
    "C2D2BC9253A4F95A06464C302C552FE8": 10,
    "80D2B8BBB1D9FBB8AEC70C802CC67BAD": 10,
    "88CB29DAAB6DD7AE3016B506C36E9F17": 10,

    # AZUL - 12
    "1F289CD1A244A837B3D946160B49E54D": 12,
    "9B1138C4B04769111A3756E7CC6E263E": 12,
    "2A0270F3B3A57F49C195A7F2B0736564": 12,
    "C0069D16731C2D1EEFF8F67ED560B89B": 12,
}

class GameResultCollector:
    def __init__(
        self,
        database: Database,
        api_url: str,
        poll_seconds: int = 15,
        timeout_seconds: int = 10,
    ):
        self.database = database
        self.api_url = api_url
        self.poll_seconds = max(10, poll_seconds)
        self.timeout_seconds = timeout_seconds
        self.last_success_at: str | None = None
        self.last_attempt_at: str | None = None
        self.last_error_type: str | None = None
        self.last_error_message: str | None = None
        self.last_response_status: int | None = None
        self.last_records_seen = 0
        self.last_inserted = 0
        self.last_duplicates = 0
        self.last_duration_seconds = 0.0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._session = requests.Session()
        self._session.headers.update({"Accept": "application/json, text/plain, */*"})

    @staticmethod
    def _number_from_record(record: Any) -> int | None:
        if not isinstance(record, dict):
            return None
        for key in ("number", "numero", "result", "result_number"):
            value = record.get(key)
            try:
                number = int(value)
                if 1 <= number <= 12:
                    return number
            except (TypeError, ValueError):
                pass
        for key in ("last_image_name", "image_name", "lastImageName", "last_image", "code", "codigo"):
            value = record.get(key)
            if value:
                match = re.search(r"([A-F0-9]{32})", str(value).upper())
                if match and match.group(1) in IMAGE_NUMBER_BY_CODE:
                    return IMAGE_NUMBER_BY_CODE[match.group(1)]
        return None

    @staticmethod
    def _records(payload: Any) -> list[dict[str, Any]]:
        data = payload.get("data") if isinstance(payload, dict) else None
        if isinstance(data, list):
            # The supplied userscript reverses this array to find the newest item.
            return [row for row in data if isinstance(row, dict)]
        if isinstance(data, dict):
            return [data]
        return []

    def collect_once(self) -> int:
        """Fetch and persist API records; repeated numbers are valid results.

        Deduplication is based on the API round/id or timestamp, never on the
        numeric result alone. A repeated number in a different round is saved.
        """
        started = time.monotonic()
        self.last_attempt_at = datetime.now(timezone.utc).isoformat()
        self.last_response_status = None
        self.last_records_seen = 0
        self.last_inserted = 0
        self.last_duplicates = 0
        try:
            response = None
            # Pequenas tentativas adicionais dentro da mesma janela de coleta
            # evitam perder a rodada por falhas transitórias de DNS/rede.
            for attempt in range(1, 4):
                try:
                    response = self._session.get(
                        self.api_url,
                        timeout=(min(5, self.timeout_seconds), self.timeout_seconds),
                    )
                    self.last_response_status = response.status_code
                    response.raise_for_status()
                    break
                except requests.exceptions.HTTPError:
                    status = getattr(response, "status_code", None)
                    if status is None or status < 500 or attempt == 3:
                        raise
                    logger.warning(
                        "API retornou HTTP %s; nova tentativa %s/3 em 2 segundos.",
                        status, attempt + 1,
                    )
                except (requests.exceptions.Timeout, requests.exceptions.ConnectionError):
                    if attempt == 3:
                        raise
                    logger.warning(
                        "Falha transitória de conexão com a API; tentativa %s/3 em 2 segundos.",
                        attempt + 1,
                        exc_info=True,
                    )
                time.sleep(min(attempt, 2))
            if response is None:
                raise requests.exceptions.ConnectionError("A API não respondeu após 3 tentativas.")
            try:
                payload = response.json()
            except ValueError as exc:
                raise ValueError(
                    f"A API respondeu HTTP {response.status_code}, mas o corpo não é JSON válido."
                ) from exc

            records = self._records(payload)
            self.last_records_seen = len(records)
            if not records:
                payload_keys = sorted(payload.keys()) if isinstance(payload, dict) else type(payload).__name__
                logger.warning(
                    "API respondeu HTTP %s, mas não trouxe registros em data (estrutura=%s).",
                    response.status_code,
                    payload_keys,
                )

            inserted = 0
            duplicates = 0
            unrecognized = 0
            observed_numbers: list[int] = []
            for record in records:
                number = self._number_from_record(record)
                if number is None:
                    unrecognized += 1
                    continue
                observed_numbers.append(number)
                timestamp = self._timestamp(record)
                external_key = self._external_key(record, number, timestamp)
                if self.database.add_game_result(external_key, number, timestamp):
                    inserted += 1
                else:
                    duplicates += 1

            self.last_inserted = inserted
            self.last_duplicates = duplicates
            self.last_success_at = datetime.now(timezone.utc).isoformat()
            self.last_error_type = None
            self.last_error_message = None
            self.last_duration_seconds = time.monotonic() - started
            logger.info(
                "Coleta API concluída: HTTP=%s; registros=%s; números=%s; novos=%s; "
                "já registrados=%s; sem número reconhecido=%s; duração=%.2fs.",
                response.status_code,
                len(records),
                observed_numbers,
                inserted,
                duplicates,
                unrecognized,
                self.last_duration_seconds,
            )
            return inserted
        except Exception as exc:
            self.last_error_type = type(exc).__name__
            self.last_error_message = str(exc)
            self.last_duration_seconds = time.monotonic() - started
            raise

    @staticmethod
    def _timestamp(record: dict[str, Any]) -> str:
        for key in ("created_at", "createdAt", "time", "timestamp", "result_at"):
            value = record.get(key)
            if value is None:
                continue
            try:
                if isinstance(value, (int, float)) or str(value).isdigit():
                    stamp = float(value)
                    if stamp > 10_000_000_000:
                        stamp /= 1000
                    return datetime.fromtimestamp(stamp, timezone.utc).isoformat()
                parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                return parsed.astimezone(timezone.utc).isoformat()
            except (ValueError, OverflowError, OSError):
                continue
        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def _external_key(record: dict[str, Any], number: int, timestamp: str) -> str:
        for key in ("id", "round_id", "roundId", "issue", "period", "game_id"):
            value = record.get(key)
            if value is not None and str(value).strip():
                return f"{key}:{str(value).strip()}:{number}"
        # Results are minute-based. The number is part of the key so two
        # consecutive rounds with the same number remain distinct.
        parsed = datetime.fromisoformat(timestamp)
        minute = int(parsed.timestamp() // 60)
        return f"minute:{minute}:{number}"

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="game-result-collector",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)
        try:
            self._session.close()
        except Exception:
            logger.debug("Falha ao fechar a sessão HTTP do coletor.", exc_info=True)

    @staticmethod
    def _seconds_until_next_poll(now: datetime | None = None) -> float:
        """Return delay until the next minute at second 15 (local machine time)."""
        current = now or datetime.now()
        target = current.replace(second=15, microsecond=0)
        if target <= current:
            # Always schedule a future :15, never run twice in the same minute.
            from datetime import timedelta

            target += timedelta(minutes=1)
        return max(0.0, (target - current).total_seconds())

    def _run(self) -> None:
        # Align every request to HH:MM:15 instead of polling every N seconds.
        while not self._stop.is_set():
            delay = self._seconds_until_next_poll()
            if self._stop.wait(delay):
                break
            try:
                self.collect_once()
            except requests.exceptions.Timeout as exc:
                logger.warning(
                    "Timeout ao consultar API após %.2fs (limite=%ss): %s",
                    self.last_duration_seconds,
                    self.timeout_seconds,
                    exc,
                    exc_info=True,
                )
            except requests.exceptions.HTTPError as exc:
                status = self.last_response_status
                logger.error(
                    "API retornou erro HTTP %s: %s",
                    status if status is not None else "desconhecido",
                    exc,
                    exc_info=True,
                )
            except requests.exceptions.ConnectionError as exc:
                logger.warning(
                    "Falha de conexão com a API (%s): %s",
                    type(exc).__name__,
                    exc,
                    exc_info=True,
                )
            except requests.exceptions.RequestException as exc:
                logger.error(
                    "Erro HTTP/requisição ao consultar API (%s): %s",
                    type(exc).__name__,
                    exc,
                    exc_info=True,
                )
            except Exception as exc:
                logger.exception(
                    "Falha inesperada no coletor (%s): %s",
                    type(exc).__name__,
                    exc,
                )
