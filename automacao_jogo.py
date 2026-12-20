"""Operation scheduling and guarded Playwright UI adapter.

Live confirmation is impossible unless ENABLE_REAL_OPERATIONS=true in the
deployment environment. The default path is simulation-only.
"""

from __future__ import annotations

import asyncio
import gc
import json
import logging
import re
import subprocess
import sys
import os
from pathlib import Path
import threading
import time
from datetime import datetime, time as clock_time, timedelta, timezone
from decimal import Decimal, ROUND_DOWN
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

from autenticacao import decrypt_value
from config import Settings
from database import Database
from estrategia import Signal, analyze_transitions
from gestao_banca import create_status, outcome_profit, parse_decimal

logger = logging.getLogger(__name__)
STRATEGY_RESET_SECONDS = 2 * 60 * 60
BROWSER_CLEANUP_INTERVAL_SECONDS = 2 * 60 * 60
ALLOWED_HOSTS = {"pa3333.com", "www.pa3333.com", "pa333.com", "www.pa333.com"}
MONEY_PATTERN = re.compile(r"R\$\s*([\d.,]+)", re.IGNORECASE)

# Instalação compartilhada: uma única instalação Chromium por processo/ambiente.
_CHROMIUM_INSTALL_LOCK = threading.Lock()
_CHROMIUM_READY_PATH: str | None = None


def ensure_chromium_installed(settings: Settings) -> str:
    """Garante Chromium compatível com o Playwright, sem downloads concorrentes."""
    global _CHROMIUM_READY_PATH
    with _CHROMIUM_INSTALL_LOCK:
        browser_dir = Path(
            os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
            or (settings.data_dir / "playwright-browsers")
        ).expanduser().resolve()
        browser_dir.mkdir(parents=True, exist_ok=True)
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(browser_dir)
        os.environ.setdefault("PLAYWRIGHT_SKIP_BROWSER_GC", "1")

        from playwright.sync_api import sync_playwright

        def executable_path() -> str:
            driver = sync_playwright().start()
            try:
                return driver.chromium.executable_path
            finally:
                driver.stop()

        expected = executable_path()
        if _CHROMIUM_READY_PATH == expected and Path(expected).is_file():
            return expected
        if Path(expected).is_file():
            logger.info("Chromium já instalado e disponível: %s", expected)
        else:
            logger.info(
                "Chromium ausente. Instalando versão compatível com o Playwright em %s.",
                browser_dir,
            )
            result = subprocess.run(
                [sys.executable, "-m", "playwright", "install", "chromium"],
                env=os.environ.copy(),
                capture_output=True,
                text=True,
                timeout=900,
                check=False,
            )
            if result.stdout:
                logger.info("Saída da instalação do Chromium: %s", result.stdout[-4000:])
            if result.returncode != 0:
                detail = (result.stderr or result.stdout or "sem detalhes")[-3000:]
                logger.error("Falha na instalação do Chromium: %s", detail)
                raise RuntimeError(
                    "Não foi possível instalar o Chromium automaticamente. "
                    "Verifique a conexão e as dependências Linux do ambiente."
                )
            expected = executable_path()
            if not Path(expected).is_file():
                raise RuntimeError(
                    f"A instalação terminou, mas o executável Chromium não existe: {expected}"
                )
            logger.info("Chromium instalado e validado: %s", expected)

        # Detecta bibliotecas Linux ausentes sem tentar alterar o sistema/apt.
        if sys.platform.startswith("linux"):
            check = subprocess.run(
                ["ldd", expected], capture_output=True, text=True, check=False
            )
            missing = [
                line.strip() for line in (check.stdout + check.stderr).splitlines()
                if "not found" in line
            ]
            if missing:
                logger.error("Dependências Linux ausentes do Chromium: %s", "; ".join(missing))
                raise RuntimeError(
                    "Chromium foi encontrado, mas faltam bibliotecas do Linux: "
                    + "; ".join(missing[:8])
                    + ". Instale as dependências do Playwright na imagem/ambiente."
                )
        _CHROMIUM_READY_PATH = expected
        logger.info("Ambiente Chromium pronto para uso.")
        return expected


class BetConfirmationUncertain(RuntimeError):
    """The submit click may have reached the platform, so it must not be retried."""


def _money_from_text(text: str) -> Decimal:
    match = MONEY_PATTERN.search(text or "")
    if not match:
        raise RuntimeError("Não foi possível ler um valor monetário na página.")
    return parse_decimal(match.group(1))


def _whole_bankroll(value: Any, label: str = "A banca inicial") -> Decimal:
    """Converte a banca para reais inteiros, sempre descartando os centavos."""
    amount = parse_decimal(value)
    if amount <= 0:
        raise ValueError(f"{label} precisa ser maior que zero.")
    # int(Decimal) descarta a parte fracionária; como a banca precisa ser
    # positiva, isso equivale a arredondar para baixo (R$ 150,75 -> R$ 150).
    whole = Decimal(int(amount))
    if whole <= 0:
        raise ValueError(f"{label} precisa ser de pelo menos R$ 1,00.")
    return whole


def _is_safe_game_url(url: str, game_url: str) -> bool:
    """Valida o domínio oficial sem exigir que o SPA preserve `?cur=game`."""
    try:
        actual = urlparse(url)
        expected = urlparse(game_url)
        query = parse_qs(actual.query)
        cur = query.get("cur")
        return (
            actual.scheme == "https"
            and actual.hostname in ALLOWED_HOSTS
            and expected.hostname in ALLOWED_HOSTS
            and actual.path in ("", "/")
            # O PA3333 pode remover `cur=game` durante a navegação interna do
            # uni-app. Se o parâmetro existir, precisa continuar apontando ao jogo.
            and (cur is None or cur == ["game"])
        )
    except Exception:
        return False


class GameBrowser:
    """A single headless browser session for one user."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.playwright: Any = None
        self.browser: Any = None
        self.page: Any = None
        self.context: Any = None
        # Serializa validação, navegação e recuperação: duas rotinas nunca
        # executam login/reconexão concorrente na mesma conta.
        self._session_lock = threading.RLock()
        # Mantidos apenas na memória do processo para permitir novo login se a
        # plataforma expirar a sessão durante as operações.
        self._username: str | None = None
        self._password: str | None = None

    def open_and_login(self, username: str, password: str) -> None:
        """Abre a página inicial, entra pelo botão e autentica no formulário SPA."""
        self._username = username
        self._password = password
        home_url = "https://www.pa3333.com/"
        login_host = urlparse(self.settings.game_login_url)
        game_host = urlparse(self.settings.game_url)
        home_host = urlparse(home_url)

        for parsed, label in (
            (home_host, "página inicial"),
            (login_host, "página de login"),
            (game_host, "página do jogo"),
        ):
            if parsed.scheme != "https" or parsed.hostname not in ALLOWED_HOSTS:
                raise RuntimeError(f"O endereço da {label} não pertence ao domínio permitido.")

        ensure_chromium_installed(self.settings)
        from playwright.sync_api import sync_playwright

        self.playwright = sync_playwright().start()
        self.browser = self.playwright.chromium.launch(
            headless=True,
            args=[
                "--disable-background-networking",
                "--disable-background-timer-throttling",
                "--disable-renderer-backgrounding",
                "--disable-extensions",
                "--disable-sync",
                "--no-first-run",
                "--no-default-browser-check",
            ],
        )
        # Contexto explícito e exclusivo desta instância/usuário.
        self.context = self.browser.new_context(viewport={"width": 1366, "height": 768})
        self.page = self.context.new_page()
        self.page.set_default_timeout(20000)
        self.page.set_default_navigation_timeout(35000)

        logger.info("Abrindo página inicial do PA3333.")
        self.page.goto(home_url, wait_until="domcontentloaded", timeout=35000)
        if urlparse(self.page.url).hostname not in ALLOWED_HOSTS:
            raise RuntimeError("A página inicial redirecionou para um domínio não permitido.")

        # O site exige que a tela de login seja aberta pelo botão da página inicial.
        connect_button = self.page.locator("uni-view.login_btn_text").filter(
            has_text=re.compile(r"^\s*CONECTAR-SE\s*$", re.IGNORECASE)
        ).first
        connect_button.wait_for(state="visible", timeout=30000)
        connect_button.click(timeout=20000)

        # Aguarda os COMPONENTES visíveis, não o input nativo: no PA3333 o
        # input interno pode ser intencionalmente ocultado pelo componente uni-app.
        username_box = self.page.locator('uni-view[data-type="email"]').first
        password_box = self.page.locator('uni-view[data-type="pwd"]').first
        username_box.wait_for(state="visible", timeout=30000)
        password_box.wait_for(state="visible", timeout=30000)

        current_url = urlparse(self.page.url)
        if current_url.hostname not in ALLOWED_HOSTS:
            raise RuntimeError("A página de login está em um domínio não permitido.")
        if not current_url.path.rstrip("/").endswith("/pages/my/login"):
            logger.warning("Formulário apareceu em rota inesperada: %s", self.page.url)

        def fill_custom_field(box: Any, selector: str, value: str, label: str) -> None:
            field = box.locator(selector).first
            if field.count() == 0:
                raise RuntimeError(f"Campo de {label} não encontrado na tela de login.")

            # Primeiro usa a interação normal do usuário: clica no componente
            # visível (que deve encaminhar o foco ao input interno) e digita.
            box.click(timeout=10000)
            self.page.keyboard.insert_text(value)
            self.page.wait_for_timeout(150)

            try:
                current_value = field.input_value(timeout=3000)
            except Exception:
                current_value = ""

            # Alguns builds do uni-app mantêm o input nativo oculto e não
            # encaminham o foco. Nesse caso atualiza o elemento pelo setter
            # nativo e dispara eventos input/change para atualizar o Vue.
            if current_value != value:
                field.evaluate(
                    """(el, val) => {
                        const setter = Object.getOwnPropertyDescriptor(
                            window.HTMLInputElement.prototype, 'value'
                        ).set;
                        setter.call(el, val);
                        el.dispatchEvent(new InputEvent('input', {
                            bubbles: true, inputType: 'insertText', data: val
                        }));
                        el.dispatchEvent(new Event('change', { bubbles: true }));
                    }""",
                    value,
                )
                self.page.wait_for_timeout(150)
                try:
                    current_value = field.input_value(timeout=3000)
                except Exception:
                    current_value = ""

            if current_value != value:
                raise RuntimeError(f"Não foi possível preencher o campo de {label}.")

        username_selector = "input.uni-input-input"
        password_selector = 'input.uni-input-input[type="password"], input[type="password"]'
        fill_custom_field(username_box, username_selector, username, "usuário")
        fill_custom_field(password_box, password_selector, password, "senha")

        login_button = self.page.locator("uni-button.bg-blackblueplus").filter(
            has_text=re.compile(r"CONECTE-SE", re.IGNORECASE)
        ).first
        login_button.wait_for(state="visible", timeout=20000)
        login_button.click(timeout=20000)

        # Aguarda uma evidência de que a autenticação terminou. Não presume
        # sucesso apenas pelo clique: procura saída da rota de login ou mensagem
        # de erro explícita antes de abrir o jogo.
        login_deadline = time.monotonic() + 20
        login_error_pattern = re.compile(
            r"senha|usuário|usuario|incorreto|inválid|falha|erro|失败|密码",
            re.IGNORECASE,
        )
        while time.monotonic() < login_deadline:
            current = urlparse(self.page.url)
            if current.hostname not in ALLOWED_HOSTS:
                raise RuntimeError("O site redirecionou para um domínio não permitido após o login.")
            if not current.path.rstrip("/").endswith("/pages/my/login"):
                break
            # O formulário pode continuar na mesma rota em caso de credenciais
            # inválidas; não registra o texto para evitar expor dados de sessão.
            try:
                page_text = self.page.locator("body").inner_text(timeout=1500)
                if login_error_pattern.search(page_text) and re.search(
                    r"incorreto|inválid|falha|erro", page_text, re.IGNORECASE
                ):
                    raise RuntimeError("O PA3333 exibiu uma mensagem de erro no login.")
            except RuntimeError:
                raise
            except Exception:
                pass
            self.page.wait_for_timeout(500)

        current = urlparse(self.page.url)
        if (
            current.path.rstrip("/").endswith("/pages/my/login")
            and username_box.is_visible()
        ):
            raise RuntimeError(
                "O formulário de login continuou aberto após o envio; "
                "verifique usuário, senha ou eventual validação do site."
            )

        # Se o site mudou a rota ou ocultou o formulário, segue para o jogo.
        # O painel do jogo será a confirmação final da sessão autenticada.
        logger.info("Login enviado; abrindo a página do jogo.")
        self.page.goto(self.settings.game_url, wait_until="domcontentloaded", timeout=35000)
        if not _is_safe_game_url(self.page.url, self.settings.game_url):
            raise RuntimeError("A página do jogo não corresponde ao endereço oficial configurado.")
        self._wait_for_game_panel(timeout=35000)
        logger.info("Sessão PA3333 pronta; painel do jogo validado.")

    def _wait_for_game_panel(self, timeout: int = 15000) -> None:
        """Valida URL e sinais independentes do DOM do jogo (SPA/uni-app)."""
        if not self.page or self.page.is_closed():
            raise RuntimeError("A aba do PA3333 foi fechada.")
        if not _is_safe_game_url(self.page.url, self.settings.game_url):
            raise RuntimeError(f"Endereço atual fora da página do jogo: {self.page.url}")
        deadline = time.monotonic() + timeout / 1000
        selectors = (
            'uni-view[data-type="blue"].bg-bet-blue',
            'uni-view[data-type="blue"]',
            'uni-view.bg-bet-blue',
            '[data-type="blue"]',
        )
        while time.monotonic() < deadline:
            for selector in selectors:
                try:
                    candidate = self.page.locator(selector).first
                    if candidate.count() and candidate.is_visible():
                        return
                except Exception:
                    pass
            # Alguns builds alteram classes/estrutura; o texto combinado das
            # áreas de aposta e saldo é uma segunda evidência de página válida.
            try:
                body = self.page.locator("body").inner_text(timeout=700).lower()
                has_colors = "azul" in body and "vermelho" in body
                has_game_context = any(word in body for word in ("saldo", "apostar", "aposta", "confirmar"))
                if has_colors and has_game_context:
                    return
                if "conectar-se" in body or "senha" in body and "usuário" in body:
                    raise RuntimeError("A sessão foi redirecionada para a tela de autenticação.")
            except RuntimeError:
                raise
            except Exception:
                pass
            self.page.wait_for_timeout(250)
        raise TimeoutError("A página abriu, mas não apresentou evidências suficientes do painel do jogo.")

    def _is_auth_screen(self) -> bool:
        """Detecta tela de autenticação pela rota ou pelos campos visíveis."""
        if not self.page or self.page.is_closed():
            return False
        try:
            current = urlparse(self.page.url)
            if current.hostname not in ALLOWED_HOSTS:
                raise RuntimeError("O navegador foi redirecionado para um domínio não permitido.")
            if current.path.rstrip("/").endswith("/pages/my/login"):
                return True
            body = self.page.locator("body").inner_text(timeout=1200).lower()
            has_login_fields = (
                self.page.locator('uni-view[data-type="email"]').count() > 0
                and self.page.locator('uni-view[data-type="pwd"]').count() > 0
            )
            return has_login_fields or (
                "conectar-se" in body and ("senha" in body or "usuário" in body or "usuario" in body)
            )
        except RuntimeError:
            raise
        except Exception:
            return False

    def ensure_connected(self) -> None:
        """Ao detectar desconexão, descarta o contexto e faz login do zero.

        Nenhum storage_state, cookie ou token é gravado em disco. O contexto
        Playwright é temporário e é fechado antes de cada novo login.
        """
        with self._session_lock:
            browser_lost = (
                not self.browser or not self.page or
                (self.page is not None and self.page.is_closed())
            )
            auth_lost = False
            if not browser_lost:
                auth_lost = self._is_auth_screen()
                if not auth_lost:
                    try:
                        self._wait_for_game_panel(timeout=1800)
                        return
                    except RuntimeError as exc:
                        if "domínio" in str(exc).lower():
                            raise
                        auth_lost = self._is_auth_screen()
                        if not auth_lost:
                            logger.info("Validação temporária da página falhou: %s", exc)
                    except Exception as exc:
                        logger.info("Falha temporária ao validar a página: %s", type(exc).__name__)

                # Uma falha transitória de rede/navegação não é necessariamente
                # logout. Tenta reabrir o jogo uma vez; se o site devolver login,
                # abandona todo o contexto e autentica novamente.
                if not auth_lost:
                    try:
                        self.page.goto(
                            self.settings.game_url,
                            wait_until="domcontentloaded",
                            timeout=12000,
                        )
                        if self._is_auth_screen():
                            auth_lost = True
                        else:
                            self._wait_for_game_panel(timeout=7000)
                            logger.info("Página do jogo validada no contexto atual.")
                            return
                    except RuntimeError as exc:
                        if "domínio" in str(exc).lower():
                            raise
                        auth_lost = self._is_auth_screen()
                        logger.warning("Não foi possível validar a página do jogo (%s).", type(exc).__name__)
                    except Exception as exc:
                        logger.warning("Falha ao reabrir a página do jogo (%s).", type(exc).__name__)
                        auth_lost = self._is_auth_screen()

                    if not auth_lost:
                        logger.warning("Navegação ainda instável; nenhuma operação será liberada até validar o painel.")
                        raise RuntimeError("Página do jogo indisponível; aguardando nova tentativa de conexão.")

            if not self._username or not self._password:
                raise RuntimeError("Desconexão detectada, mas as credenciais não estão disponíveis para novo login.")

            logger.warning("Desconexão do PA3333 detectada; descartando contexto temporário e fazendo novo login.")
            self.close()  # fecha contexto e elimina cookies/storage apenas em memória
            self.playwright = self.browser = self.context = self.page = None
            self.open_and_login(self._username, self._password)
            self._wait_for_game_panel(timeout=15000)
            logger.info("Novo login no PA3333 concluído; painel validado.")

    def read_balance(self) -> Decimal:
        """Lê o valor diretamente do span interno do componente SALDO do PA3333."""
        self.ensure_connected()

        # Estrutura observada no PA3333:
        # <uni-view class="margin-top-xs">SALDO:
        #   <uni-text><span>R$10.69</span></uni-text>
        # </uni-view>
        # Primeiro procura o componente específico; o seletor amplo fica como
        # alternativa para não quebrar caso o site altere/remova a classe.
        selectors = (
            "uni-view.margin-top-xs",
            "uni-view",
        )
        deadline = time.monotonic() + 15
        saw_zero = False
        last_balance_text = ""

        while time.monotonic() < deadline:
            positive_values: list[tuple[int, Decimal]] = []

            for selector in selectors:
                candidates = self.page.locator(selector).filter(
                    has_text=re.compile(r"SALDO\s*:", re.IGNORECASE)
                )
                try:
                    count = candidates.count()
                except Exception:
                    count = 0

                for index in range(count):
                    try:
                        candidate = candidates.nth(index)
                        candidate_text = candidate.inner_text(timeout=1500).strip()
                        if not re.search(r"SALDO\s*:", candidate_text, re.IGNORECASE):
                            continue

                        # O saldo está no span filho de uni-text. Ler esse nó
                        # evita capturar texto duplicado de contêineres externos.
                        value_nodes = candidate.locator("uni-text span")
                        node_count = value_nodes.count()
                        if node_count:
                            raw_value = value_nodes.first.inner_text(timeout=1500).strip()
                        else:
                            # Compatibilidade caso o PA3333 mude o HTML.
                            raw_value = candidate_text

                        value = _money_from_text(raw_value)
                        if value > 0:
                            positive_values.append((len(candidate_text), value))
                        else:
                            saw_zero = True
                            last_balance_text = raw_value[:160]
                    except Exception:
                        continue

                # Se encontrou um saldo positivo no seletor específico, não
                # precisa consultar os contêineres genéricos da página.
                if positive_values:
                    break

            if positive_values:
                positive_values.sort(key=lambda item: item[0])
                return positive_values[0][1]

            self.page.wait_for_timeout(300)

        if saw_zero:
            logger.error(
                "O PA3333 exibiu saldo zero durante a leitura; texto observado: %s",
                last_balance_text,
            )
            raise RuntimeError(
                "O PA3333 exibiu saldo R$ 0,00. Confira se a conta está com saldo disponível; "
                "nenhuma entrada foi realizada."
            )
        raise RuntimeError(
            "Não foi possível localizar o valor dentro de SALDO (uni-text span) "
            "na página do PA3333; operação bloqueada."
        )

    def _bet_panel(self, color: str) -> Any:
        selector = ".bet-money-btn-blue" if color == "AZUL" else ".bet-money-btn-red"
        keyboard = self.page.locator(selector).first
        keyboard.wait_for(state="visible", timeout=10000)
        panel = keyboard.locator("..")
        panel.wait_for(state="visible", timeout=10000)
        return panel

    def _dismiss_blocking_modal(self, timeout: int = 3500) -> None:
        """Fecha modal informativo somente por controle explícito de saída."""
        if not self.page or self.page.is_closed():
            raise RuntimeError("A página do PA3333 não está disponível.")

        modals = self.page.locator(".cu-modal.show")
        try:
            modal_count = modals.count()
        except Exception:
            modal_count = 0

        for modal_index in range(modal_count):
            modal = modals.nth(modal_index)
            try:
                if not modal.is_visible():
                    continue
            except Exception:
                continue

            # Nunca clica em Confirmar, Apostar, OK de aposta ou controles
            # desconhecidos. Só aceita rótulos inequívocos de fechamento.
            controls = modal.locator(
                'button, uni-button, [role="button"], '
                '[aria-label], [title], [class*="close"], [class*="Close"]'
            )
            try:
                control_count = min(controls.count(), 30)
            except Exception:
                control_count = 0

            closed = False
            for index in range(control_count):
                control = controls.nth(index)
                try:
                    if not control.is_visible() or not control.is_enabled():
                        continue
                    label = " ".join(filter(None, [
                        control.inner_text(timeout=500).strip(),
                        control.get_attribute("aria-label") or "",
                        control.get_attribute("title") or "",
                        control.get_attribute("class") or "",
                    ])).strip().lower()
                except Exception:
                    continue

                if not re.search(
                    r"(^|[^a-z])(fechar|close|entendi|got it|dismiss)([^a-z]|$)|[×✕✖]|cuicon-close|icon-close",
                    label,
                ):
                    continue

                try:
                    control.click(timeout=1500)
                    modal.wait_for(state="hidden", timeout=timeout)
                    closed = True
                    logger.info("Modal informativo do PA3333 fechado antes da entrada.")
                    break
                except Exception:
                    continue

            if not closed:
                # Escape é uma ação de fechamento, não de confirmação de aposta.
                try:
                    self.page.keyboard.press("Escape")
                    modal.wait_for(state="hidden", timeout=1000)
                    closed = True
                    logger.info("Modal do PA3333 fechado com Escape.")
                except Exception:
                    pass

            if not closed:
                raise RuntimeError(
                    "O PA3333 está exibindo uma janela (modal) que bloqueia os controles. "
                    "Feche a janela na plataforma; nenhuma entrada foi confirmada."
                )

    def place_bet(self, color: str, amount: Decimal) -> None:
        if not self.settings.real_operations_enabled:
            raise PermissionError("Confirmação real desabilitada no ambiente.")
        if color not in {"AZUL", "VERMELHO"} or amount < Decimal("1"):
            raise ValueError("Cor ou valor de entrada inválido.")
        self.ensure_connected()
        if not self.page or not _is_safe_game_url(self.page.url, self.settings.game_url):
            raise RuntimeError(
                f"Página do jogo inválida após tentar reconectar ({self.page.url if self.page else 'sem página'}); "
                "nenhuma entrada foi confirmada."
            )

        # Pop-ups do PA3333 (.cu-modal.show) podem ficar sobre o painel e
        # interceptar o clique. Fecha apenas janelas informativas reconhecidas.
        self._dismiss_blocking_modal()

        color_selector = (
            'uni-view[data-type="blue"].bg-bet-blue'
            if color == "AZUL"
            else 'uni-view[data-type="red"].bg-bet-red'
        )
        color_button = self.page.locator(color_selector).first
        color_button.wait_for(state="visible", timeout=10000)
        color_button.click(timeout=8000)
        panel = self._bet_panel(color)

        current_selector = ".text-bet-blue" if color == "AZUL" else ".text-bet-red"
        current = panel.locator(current_selector).first
        current.wait_for(state="visible", timeout=5000)
        existing = _money_from_text(current.inner_text()) if "R$" in current.inner_text() else Decimal("0")
        if existing != Decimal("0"):
            panel.get_by_text("REDEFINIR", exact=True).first.click()
            self.page.wait_for_timeout(300)

        keyboard = self.page.locator(
            ".bet-money-btn-blue" if color == "AZUL" else ".bet-money-btn-red"
        ).first
        buttons = keyboard.locator("uni-button[data-money]")
        denominations: list[int] = []
        for index in range(buttons.count()):
            raw = buttons.nth(index).get_attribute("data-money")
            try:
                value = Decimal(str(raw).replace(",", "."))
                if value > 0 and value == value.to_integral_value():
                    denominations.append(int(value))
            except Exception:
                continue
        denominations = sorted(set(denominations), reverse=True)
        remaining = int(amount)
        if amount != Decimal(remaining) or not denominations:
            raise RuntimeError("A entrada não pode ser montada exatamente com as fichas disponíveis.")
        for denomination in denominations:
            quantity, remaining = divmod(remaining, denomination)
            for _ in range(quantity):
                keyboard.locator(f'uni-button[data-money="{denomination}"]').first.click()
                self.page.wait_for_timeout(200)
        if remaining:
            raise RuntimeError("As fichas disponíveis não formam o valor exato.")

        shown = _money_from_text(current.inner_text())
        if shown != amount:
            raise RuntimeError("O valor exibido não confere; nenhuma confirmação foi enviada.")
        if not _is_safe_game_url(self.page.url, self.settings.game_url):
            raise RuntimeError("A página mudou antes da confirmação.")

        confirm_selector = (
            "uni-button.bg-blue[data-type='1']"
            if color == "AZUL"
            else "uni-button.bg-red[data-type='1']"
        )
        confirm = panel.locator(confirm_selector).first
        confirm.wait_for(state="visible", timeout=5000)
        # This is the only live confirmation click. The caller inserts a
        # reservation first, and the environment flag is checked again here.
        try:
            confirm.click()
        except Exception as exc:
            raise BetConfirmationUncertain(
                "A resposta do clique de confirmação ficou ambígua."
            ) from exc

    def close(self) -> None:
        try:
            if self.context:
                try:
                    self.context.close()
                except Exception:
                    pass
            if self.browser:
                try:
                    self.browser.close()
                except Exception:
                    pass
        finally:
            if self.playwright:
                try:
                    self.playwright.stop()
                except Exception:
                    pass
            self.context = None
            self.page = None
            self.browser = None
            self.playwright = None
            # Libera referências Python depois de encerrar o processo Chromium.
            gc.collect()


class OperationManager:
    def __init__(
        self,
        database: Database,
        settings: Settings,
        notifier: Callable[[int, str], None],
    ):
        self.database = database
        self.settings = settings
        self.notifier = notifier
        self._threads: dict[int, threading.Thread] = {}
        self._events: dict[int, threading.Event] = {}
        self._lock = threading.RLock()
        self._daily_stop_notices: set[str] = set()
        self._daily_end_notices: set[str] = set()
        # A análise normal e sua janela de 2 horas são globais para todas as
        # contas. O estado fica no SQLite para sobreviver a /iniciar e a
        # reinicializações do processo do bot.
        self._shared_signal_cache: dict[tuple[Any, ...], Signal | None] = {}
        self._analysis_start_result_id: int | None = None
        self._analysis_reset_at: float = 0.0
        self._initialize_shared_analysis_window()
        # Evita repetir o mesmo aviso a cada ciclo quando há banca diária
        # antiga/inválida gravada no banco de dados.
        self._daily_bank_warnings: set[int] = set()

    def start_user(self, user_id: int, *, scheduled: bool) -> tuple[bool, str]:
        user = self.database.get_user(user_id)
        if not user or user["status"] != "active":
            return False, "Seu cadastro não está ativo."
        if self.settings.real_operations_enabled and not (
            user.get("platform_login_enc") and user.get("platform_password_enc")
        ):
            return False, "Configure o login e a senha da plataforma em /config antes de iniciar."
        if not user.get("starting_bank"):
            return False, "Configure sua banca inicial em /config antes de iniciar."

        # Prepara o navegador antes de habilitar a conta. O lock global impede
        # downloads simultâneos quando vários usuários iniciam juntos.
        if self.settings.real_operations_enabled:
            try:
                ensure_chromium_installed(self.settings)
            except Exception as exc:
                logger.exception("Preparação do Chromium falhou ao iniciar usuário %s.", user_id)
                return False, f"Não foi possível preparar o Chromium: {exc}"

        with self._lock:
            current = self._threads.get(user_id)
            event = self._events.get(user_id)
        if current and current.is_alive() and event and event.is_set():
            current.join(timeout=5)
        if current and current.is_alive():
            self.database.update_user(user_id, auto_enabled=1, auto_scheduled=int(scheduled))
            return True, "Operações já estão em andamento; as preferências foram atualizadas."

        self.database.update_user(user_id, auto_enabled=1, auto_scheduled=int(scheduled))
        with self._lock:
            # Re-check after waiting for a previous worker to exit.
            current = self._threads.get(user_id)
            if current and current.is_alive():
                return True, "Operações já estão em andamento."
            stop_event = threading.Event()
            thread = threading.Thread(
                target=self._run_user,
                args=(user_id, stop_event),
                name=f"operation-user-{user_id}",
                daemon=True,
            )
            self._events[user_id] = stop_event
            self._threads[user_id] = thread
            thread.start()
        mode = "real" if self.settings.real_operations_enabled else "simulação"
        start_time = (
            user.get("auto_start_time") or self.settings.default_start_time
            if scheduled
            else self.database.get_setting("start_time", self.settings.default_start_time)
        )
        end_time = self.database.get_setting("end_time", self.settings.default_end_time)
        schedule = (
            f"diariamente entre {start_time} e {end_time}; "
            "a sessão será aberta apenas no início da janela"
            if scheduled
            else f"agora, respeitando a janela {start_time}–{end_time}"
        )
        return True, f"Modo {mode} ativado: {schedule}."

    def stop_user(self, user_id: int) -> bool:
        user = self.database.get_user(user_id)
        if user and user["status"] in {"active", "blocked"}:
            self.database.update_user(user_id, auto_enabled=0, auto_scheduled=0)
        with self._lock:
            event = self._events.get(user_id)
            if event:
                event.set()
            thread = self._threads.get(user_id)
        if thread and thread.is_alive():
            return True
        return False

    async def stop_user_and_wait(self, user_id: int, timeout: float = 20) -> bool:
        self.stop_user(user_id)
        with self._lock:
            thread = self._threads.get(user_id)
        if not thread or not thread.is_alive() or thread is threading.current_thread():
            return True
        await asyncio.to_thread(thread.join, timeout)
        return not thread.is_alive()

    def stop_all(self) -> None:
        with self._lock:
            events = list(self._events.values())
            threads = list(self._threads.values())
        for event in events:
            event.set()
        for thread in threads:
            thread.join(timeout=3)

    def restore_enabled_users(self) -> None:
        for row in self.database.get_auto_users():
            self.start_user(int(row["user_id"]), scheduled=bool(row["auto_scheduled"]))

    def is_running(self, user_id: int) -> bool:
        with self._lock:
            thread = self._threads.get(user_id)
            return bool(thread and thread.is_alive())

    def running_count(self) -> int:
        with self._lock:
            return sum(thread.is_alive() for thread in self._threads.values())

    def _send(self, user_id: int, text: str) -> None:
        try:
            self.notifier(user_id, text)
        except Exception:
            logger.warning("Não foi possível enviar uma notificação para o usuário %s.", user_id)

    def _current_times(self, user: dict[str, Any] | None = None) -> tuple[clock_time, clock_time]:
        if user and int(user.get("auto_scheduled") or 0):
            start_text = user.get("auto_start_time") or self.settings.default_start_time
        else:
            start_text = self.database.get_setting("start_time", self.settings.default_start_time)
        end_text = self.database.get_setting("end_time", self.settings.default_end_time)
        try:
            return clock_time.fromisoformat(start_text), clock_time.fromisoformat(end_text)
        except ValueError:
            return clock_time(8, 0), clock_time(22, 59)

    def _within_hours(self, now: datetime, user: dict[str, Any] | None = None) -> bool:
        # /iniciar manual funciona em janela contínua de 24 horas.
        # A janela configurável aplica-se exclusivamente ao automático agendado.
        if not user or not int(user.get("auto_scheduled") or 0):
            return True
        start, end = self._current_times(user)
        current_minute = now.hour * 60 + now.minute
        start_minute = start.hour * 60 + start.minute
        end_minute = end.hour * 60 + end.minute
        return start_minute <= current_minute < end_minute

    def _next_even_hour_reset(self, now: datetime | None = None) -> float:
        """Timestamp of the next fixed strategy-results reset boundary.

        The default is every 2 hours (00:00, 02:00, ..., 22:00), in the
        configured timezone. The game_results table itself is never deleted.
        """
        current = now or datetime.now(self.settings.timezone)
        if current.tzinfo is None:
            current = current.replace(tzinfo=self.settings.timezone)
        else:
            current = current.astimezone(self.settings.timezone)
        configured_interval = self.database.get_setting(
            "strategy_reset_hours", str(self.settings.strategy_reset_hours)
        )
        try:
            interval = int(configured_interval)
        except (TypeError, ValueError):
            interval = 2
        if interval not in {1, 2, 3, 4, 6, 8, 12, 24}:
            interval = 2
        aligned_hour = (current.hour // interval) * interval
        boundary = current.replace(
            hour=aligned_hour, minute=0, second=0, microsecond=0
        )
        if boundary <= current:
            boundary += timedelta(hours=interval)
        return boundary.timestamp()

    def _persist_shared_analysis_window(self) -> None:
        self.database.set_setting(
            "strategy_analysis_start_result_id",
            "" if self._analysis_start_result_id is None else str(self._analysis_start_result_id),
        )
        self.database.set_setting(
            "strategy_analysis_reset_at",
            f"{self._analysis_reset_at:.6f}",
        )

    def _initialize_shared_analysis_window(self) -> None:
        """Load the one global timed analysis window, creating it only once."""
        now = time.time()
        try:
            stored_start = self.database.get_setting("strategy_analysis_start_result_id", "")
            stored_reset = self.database.get_setting("strategy_analysis_reset_at", "")
            schedule_version = self.database.get_setting("strategy_analysis_schedule_version", "")
            self._analysis_start_result_id = int(stored_start) if stored_start else None
            self._analysis_reset_at = float(stored_reset) if stored_reset else 0.0
        except (TypeError, ValueError):
            self._analysis_start_result_id = None
            self._analysis_reset_at = 0.0

        # First installation: establish a baseline. On later bot restarts,
        # preserve the existing analysis unless the shared 2-hour period elapsed.
        # Migrate the previous rolling two-hour timer to fixed even-hour
        # boundaries (00:00, 02:00, ..., 22:00) exactly once.
        if schedule_version != "2" or self._analysis_reset_at <= 0 or now >= self._analysis_reset_at:
            latest = self.database.get_latest_result()
            self._analysis_start_result_id = (
                int(latest["result_id"]) if latest else None
            )
            self._analysis_reset_at = self._next_even_hour_reset(
                datetime.now(self.settings.timezone)
            )
            self._persist_shared_analysis_window()
            self.database.set_setting("strategy_analysis_schedule_version", "2")
            reset_local = datetime.fromtimestamp(
                self._analysis_reset_at, self.settings.timezone
            ).strftime("%H:%M")
            logger.info(
                "Janela global de análise iniciada; próximo reset fixo às %s (início após resultado %s).",
                reset_local,
                self._analysis_start_result_id,
            )

    def _get_shared_analysis_start_result_id(self) -> int | None:
        """Return the shared cursor and perform at most one scheduled reset."""
        with self._lock:
            now = time.time()
            if now >= self._analysis_reset_at:
                latest = self.database.get_latest_result()
                self._analysis_start_result_id = (
                    int(latest["result_id"]) if latest else None
                )
                self._analysis_reset_at = self._next_even_hour_reset(
                    datetime.now(self.settings.timezone)
                )
                self._persist_shared_analysis_window()
                self.database.set_setting("strategy_analysis_schedule_version", "2")
                self._shared_signal_cache.clear()
                next_reset = datetime.fromtimestamp(
                    self._analysis_reset_at, self.settings.timezone
                ).strftime("%H:%M")
                logger.info(
                    "Reset global da estratégia executado em horário par; próximo reset às %s (início após resultado %s).",
                    next_reset,
                    self._analysis_start_result_id,
                )
            return self._analysis_start_result_id

    def _shared_signal_for_result(
        self,
        results: list[dict[str, Any]],
        result_id: int,
        analysis_start_result_id: int | None = None,
    ) -> Signal | None:
        confidence = float(
            self.database.get_setting("confidence", self.settings.default_confidence)
        )
        cache_key = (
            analysis_start_result_id,
            result_id,
            self.settings.strategy_window,
            self.settings.min_occurrences,
            self.settings.min_tie_occurrences,
            confidence,
            self.settings.max_continuity,
        )
        # O lock abrange o cálculo para impedir que duas sessões de usuários
        # diferentes analisem simultaneamente o mesmo resultado.
        with self._lock:
            if cache_key not in self._shared_signal_cache:
                numbers = [int(row["result_number"]) for row in results]
                self._shared_signal_cache[cache_key] = analyze_transitions(
                    numbers,
                    window=self.settings.strategy_window,
                    minimum_occurrences=self.settings.min_occurrences,
                    minimum_tie_occurrences=self.settings.min_tie_occurrences,
                    minimum_confidence=confidence,
                    max_continuity=self.settings.max_continuity,
                )
                if len(self._shared_signal_cache) > 500:
                    # Mantém o cache limitado sem afetar sinais recentes.
                    for old_key in list(self._shared_signal_cache)[:250]:
                        self._shared_signal_cache.pop(old_key, None)
            return self._shared_signal_cache[cache_key]

    @staticmethod
    def _next_browser_cleanup_time(now: datetime) -> datetime:
        """Próximo limite par do relógio local para reciclar o navegador."""
        candidate = now.replace(minute=0, second=0, microsecond=0)
        if candidate.hour % 2 == 0 and now.minute == 0 and now.second == 0:
            return candidate + timedelta(hours=2)
        candidate += timedelta(hours=1)
        if candidate.hour % 2:
            candidate += timedelta(hours=1)
        return candidate

    def _run_user(self, user_id: int, stop_event: threading.Event) -> None:
        browser: GameBrowser | None = None
        try:
            user = self.database.get_user(user_id)
            if not user or user["status"] != "active":
                return

            mode = "real" if self.settings.real_operations_enabled else "simulation"
            starting_bank = _whole_bankroll(
                user.get("starting_bank") or "0",
                "A banca configurada",
            )

            # Cada usuário mantém seu próprio cursor de processamento e seu
            # próprio navegador, mas todos consultam a mesma janela global de
            # análise compartilhada entre as contas.
            last_processed_result_id = None
            last_connection_check = 0.0
            session_started = False
            next_browser_cleanup: datetime | None = None
            while not stop_event.is_set():
                current_user = self.database.get_user(user_id)
                if (
                    not current_user
                    or current_user["status"] != "active"
                    or not int(current_user["auto_enabled"])
                ):
                    break

                now = datetime.now(self.settings.timezone)
                if next_browser_cleanup is None:
                    next_browser_cleanup = self._next_browser_cleanup_time(now)
                # Recicla o processo Chromium/Playwright nos limites fixos de
                # duas horas (00h, 02h, 04h...). O contexto antigo é fechado
                # completamente; o próximo ciclo fará login limpo, sem cookies
                # ou tokens persistidos. A coleta da API não é afetada.
                if mode == "real" and browser and now >= next_browser_cleanup:
                    logger.info(
                        "Limpeza programada do Chromium/Playwright para usuário %s; encerrando contexto antigo.",
                        user_id,
                    )
                    try:
                        browser.close()
                    finally:
                        browser = None
                        last_connection_check = 0.0
                        next_browser_cleanup = self._next_browser_cleanup_time(now)
                    logger.info(
                        "Recursos do Chromium liberados para usuário %s; será feito novo login.",
                        user_id,
                    )
                start_time, end_time = self._current_times(current_user)
                current_minute = now.hour * 60 + now.minute
                end_minute = end_time.hour * 60 + end_time.minute
                scheduled = bool(int(current_user.get("auto_scheduled") or 0))

                # Somente o automático respeita a janela diária (padrão 08:00–22:59).
                # /iniciar manual permanece ativo 24h e atravessa a virada do dia.
                if scheduled and current_minute >= end_minute:
                    if browser:
                        try:
                            browser.close()
                        finally:
                            browser = None
                            last_connection_check = 0.0
                            session_started = False
                    notice_key = f"{user_id}:{now.date().isoformat()}:fim"
                    with self._lock:
                        should_notify_end = notice_key not in self._daily_end_notices
                        self._daily_end_notices.add(notice_key)
                    if should_notify_end:
                        self._send(
                            user_id,
                            "Horário de operações encerrado às 22:59. A sessão foi fechada; "
                            "o agendamento permanece ativo e aguardará o próximo dia/horário configurado.",
                        )
                    if not scheduled:
                        self.database.update_user(user_id, auto_enabled=0, auto_scheduled=0)
                        break
                    stop_event.wait(30)
                    continue

                # Antes do horário individual, permanece desconectado.
                if scheduled and current_minute < start_time.hour * 60 + start_time.minute:
                    if browser:
                        try:
                            browser.close()
                        finally:
                            browser = None
                            last_connection_check = 0.0
                            session_started = False
                    stop_event.wait(10)
                    continue

                # Um stop diário já gravado impede novo login no mesmo dia.
                # A consulta é individual, pois cada usuário possui seus limites.
                day_key = now.date().isoformat()
                existing_day_state = self.database.get_daily_state(user_id, day_key)
                if existing_day_state and existing_day_state.get("stop_reason"):
                    if browser:
                        try:
                            browser.close()
                        finally:
                            browser = None
                            last_connection_check = 0.0
                            session_started = False
                    if scheduled:
                        stop_event.wait(30)
                        continue
                    self.database.update_user(user_id, auto_enabled=0, auto_scheduled=0)
                    break

                # Scheduled users remain logged out until their operating
                # window opens. Manual starts reach this point immediately
                # when they are inside their allowed operating window.
                if mode == "real" and browser is None:
                    username = decrypt_value(
                        current_user.get("platform_login_enc"),
                        self.settings.credentials_encryption_key,
                    )
                    password = decrypt_value(
                        current_user.get("platform_password_enc"),
                        self.settings.credentials_encryption_key,
                    )
                    browser = GameBrowser(self.settings)
                    browser.open_and_login(username, password)

                if not session_started:
                    self.database.mark_uncertain_operations(user_id)
                    self._send(
                        user_id,
                        f"Operações iniciadas no modo {'REAL' if mode == 'real' else 'SIMULAÇÃO'}. "
                        "Confira /status e /historico. Use /parar para interromper.",
                    )
                    session_started = True


                # O cursor dos resultados usados pela estratégia é global e
                # persistente. A cada STRATEGY_RESET_HOURS, os resultados
                # anteriores deixam de alimentar a análise. O histórico bruto,
                # placares, operações e estatísticas permanecem intactos.
                analysis_start_result_id = self._get_shared_analysis_start_result_id()

                # Verifica a sessão periodicamente para detectar expiração mesmo
                # quando ainda não surgiu um novo resultado/sinal.
                if mode == "real" and browser and time.monotonic() - last_connection_check >= 30:
                    try:
                        browser.ensure_connected()
                        last_connection_check = time.monotonic()
                    except Exception as exc:
                        # Não encerra a rotina nem toca na janela global de 2h.
                        # O coletor continua alimentando o banco independentemente.
                        logger.warning(
                            "Reconexão pendente para usuário %s (%s); nova tentativa no próximo ciclo.",
                            user_id, type(exc).__name__,
                        )
                        stop_event.wait(min(5, self.settings.runner_poll_seconds + 1))
                        continue

                # Compatibilidade com versões de Database que ainda não
                # aceitam o argumento after_result_id. O filtro é aplicado
                # localmente para preservar o reset da janela de análise.
                try:
                    results = self.database.get_recent_results(
                        self.settings.strategy_window,
                        after_result_id=analysis_start_result_id,
                    )
                except TypeError as exc:
                    if "after_result_id" not in str(exc):
                        raise
                    results = self.database.get_recent_results(
                        self.settings.strategy_window
                    )
                    if analysis_start_result_id is not None:
                        results = [
                            row for row in results
                            if int(row["result_id"]) > int(analysis_start_result_id)
                        ]
                if not results:
                    stop_event.wait(self.settings.runner_poll_seconds)
                    continue

                # A banca capturada no início da sessão é a referência de
                # segurança quando o cadastro ou o estado diário antigo está
                # zerado. Isso também permite resolver operações pendentes.
                martingale_recoveries = self._resolve_pending(
                    user_id,
                    current_user,
                    starting_bank,
                )
                if stop_event.is_set():
                    break
                day_key = now.date().isoformat()
                day_state = self.database.get_daily_state(user_id, day_key)
                if not day_state:
                    # A banca diária também usa o valor configurado no
                    # cadastro, inclusive no modo REAL.
                    day_start_bank = _whole_bankroll(
                        current_user.get("starting_bank") or str(starting_bank),
                        "A banca configurada",
                    )
                    day_state = self.database.get_or_create_daily_state(
                        user_id,
                        day_key,
                        str(day_start_bank),
                    )

                # Corrige em memória estados diários antigos gravados com banca
                # zero. Usa a banca inteira capturada no início desta sessão.
                # Atualiza a referência em memória para a banca cadastrada.
                # Isso corrige também estados diários criados anteriormente
                # usando o saldo da plataforma, sem zerar o resultado do dia.
                configured_bank = _whole_bankroll(
                    current_user.get("starting_bank") or str(starting_bank),
                    "A banca configurada",
                )
                stored_bank = parse_decimal(day_state.get("starting_bank") or "0")
                if stored_bank != configured_bank:
                    day_state["starting_bank"] = str(configured_bank)

                # Se o stop foi atingido ao liquidar uma operação pendente,
                # encerra a sessão do usuário antes de qualquer novo login.
                if day_state.get("stop_reason"):
                    if browser:
                        try:
                            browser.close()
                        finally:
                            browser = None
                            last_connection_check = 0.0
                            session_started = False
                    if scheduled:
                        stop_event.wait(30)
                        continue
                    self.database.update_user(user_id, auto_enabled=0, auto_scheduled=0)
                    break

                bankroll = self._bankroll_status(current_user, day_state)
                if bankroll.stop_reason:
                    self._stop_for_limit(
                        user_id,
                        bankroll.stop_reason,
                        day_state,
                        day_key,
                        scheduled=scheduled,
                    )
                    if browser:
                        try:
                            browser.close()
                        finally:
                            browser = None
                            last_connection_check = 0.0
                            session_started = False
                    if scheduled:
                        stop_event.wait(30)
                        continue
                    break

                latest_result = results[-1]
                result_id = int(latest_result["result_id"])
                if result_id != last_processed_result_id:
                    last_processed_result_id = result_id
                    recovery = next(
                        (
                            item
                            for item in martingale_recoveries
                            if item["source_result_id"] == result_id
                        ),
                        None,
                    )
                    if recovery:
                        signal = Signal(
                            origin=int(latest_result["result_number"]),
                            candidates=tuple(recovery["predicted_numbers"]),
                            color=recovery["predicted_color"],
                            confidence=float(recovery["confidence"]),
                            transitions_used=0,
                        )
                        self._process_signal(
                            user_id,
                            current_user,
                            day_state,
                            day_key,
                            signal,
                            result_id,
                            mode,
                            browser,
                            martingale_multiplier=parse_decimal(
                                recovery["martingale_multiplier"]
                            ),
                            is_martingale=True,
                        )
                    else:
                        for stale in martingale_recoveries:
                            if stale["source_result_id"] < result_id:
                                self._send(
                                    user_id,
                                    "O resultado seguinte ao Loss já passou antes da recuperação "
                                    "ser processada. Não farei uma entrada atrasada; aguardarei "
                                    "o próximo sinal normal.",
                                )
                                break
                        # Sinal normal calculado uma única vez e reutilizado
                        # por todas as sessões ativas para este resultado da API.
                        signal = self._shared_signal_for_result(
                            results, result_id, analysis_start_result_id
                        )
                        if signal:
                            self._process_signal(
                                user_id,
                                current_user,
                                day_state,
                                day_key,
                                signal,
                                result_id,
                                mode,
                                browser,
                            )

                stop_event.wait(self.settings.runner_poll_seconds)
        except Exception as exc:
            # Registra também a mensagem e o traceback para identificar a etapa
            # que falhou (por exemplo, carregamento, seletor ou autenticação).
            logger.exception(
                "Operação encerrada para usuário %s (%s): %s",
                user_id,
                type(exc).__name__,
                exc,
            )
            try:
                current = self.database.get_user(user_id)
                if current and current["status"] == "active":
                    self.database.update_user(user_id, auto_enabled=0, auto_scheduled=0)
            except Exception:
                logger.exception("Falha ao desativar o modo após erro.")
            self._send(
                user_id,
                "Operações interrompidas por uma falha de sessão ou leitura. "
                "Nenhuma nova tentativa automática foi feita. Confira /status.",
            )
        finally:
            if browser:
                try:
                    browser.close()
                except Exception:
                    logger.warning("Falha ao fechar a sessão do usuário %s.", user_id)
            with self._lock:
                self._events.pop(user_id, None)
                self._threads.pop(user_id, None)

    def _bankroll_status(self, user: dict[str, Any], day_state: dict[str, Any]) -> Any:
        return create_status(
            parse_decimal(day_state["starting_bank"]),
            parse_decimal(day_state["result"]),
            parse_decimal(user["stop_win_percent"]),
            parse_decimal(user["stop_loss_percent"]),
        )

    def _resolve_pending(
        self,
        user_id: int,
        user: dict[str, Any],
        fallback_starting_bank: Decimal | None = None,
    ) -> list[dict[str, Any]]:
        martingale_recoveries: list[dict[str, Any]] = []
        for operation in self.database.get_pending_operations(user_id):
            result = self.database.get_first_result_after(int(operation["source_result_id"]))
            if not result:
                continue
            won = result["result_color"] == operation["predicted_color"]
            stake = parse_decimal(operation["stake"])
            profit = outcome_profit(
                stake,
                won,
                parse_decimal(self.settings.payout_net_multiplier),
            )
            status = "win" if won else "loss"
            self.database.resolve_operation(
                int(operation["operation_id"]),
                status,
                str(profit),
            )
            if (
                status == "loss"
                and not int(operation.get("is_martingale") or 0)
                and int(operation.get("martingale_enabled") or 0)
            ):
                martingale_recoveries.append(
                    {
                        "source_result_id": int(result["result_id"]),
                        "predicted_numbers": [
                            int(number)
                            for number in json.loads(operation["predicted_numbers"])
                        ],
                        "predicted_color": operation["predicted_color"],
                        "confidence": float(operation["confidence"]),
                        "martingale_multiplier": operation["martingale_multiplier"],
                    }
                )
            created = datetime.fromisoformat(operation["created_at"])
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
            day_key = created.astimezone(self.settings.timezone).date().isoformat()
            initial_bank = parse_decimal(user.get("starting_bank") or "0")
            if initial_bank > 0:
                initial_bank = _whole_bankroll(initial_bank, "A banca configurada")
            elif fallback_starting_bank is not None:
                initial_bank = _whole_bankroll(fallback_starting_bank)

            # A banca cadastrada é a referência de gestão também ao resolver
            # operações pendentes. O saldo da plataforma é validado na entrada.
            state = self.database.get_or_create_daily_state(
                user_id,
                day_key,
                str(initial_bank),
            )
            # Não reutiliza uma banca antiga salva no estado diário quando
            # o usuário já tem uma banca configurada no cadastro.
            if initial_bank <= 0:
                stored_initial_bank = parse_decimal(state.get("starting_bank") or "0")
                if stored_initial_bank > 0:
                    initial_bank = _whole_bankroll(stored_initial_bank)
                else:
                    raise ValueError(
                        "A banca diária está zerada e não existe banca válida de referência."
                    )
            state["starting_bank"] = str(initial_bank)
            updated_result = parse_decimal(state["result"]) + profit
            limits = self._bankroll_status(
                {**user, "stop_win_percent": user["stop_win_percent"], "stop_loss_percent": user["stop_loss_percent"]},
                {**state, "starting_bank": str(initial_bank), "result": str(updated_result)},
            )
            self.database.update_daily_state(
                user_id,
                day_key,
                str(updated_result),
                limits.stop_reason,
            )
            self._send(
                user_id,
                f"Resultado: {'WIN' if won else 'LOSS'} | "
                f"entrada R${stake:.0f} | variação R${profit:.2f} | "
                f"resultado do dia R${updated_result:.2f}.",
            )
            if limits.stop_reason and day_key == datetime.now(self.settings.timezone).date().isoformat():
                self._stop_for_limit(
                    user_id,
                    limits.stop_reason,
                    {**state, "result": str(updated_result)},
                    day_key,
                    scheduled=bool(user["auto_scheduled"]),
                )
        return martingale_recoveries

    def _process_signal(
        self,
        user_id: int,
        user: dict[str, Any],
        day_state: dict[str, Any],
        day_key: str,
        signal: Signal,
        source_result_id: int,
        mode: str,
        browser: GameBrowser | None,
        *,
        martingale_multiplier: Decimal | None = None,
        is_martingale: bool = False,
    ) -> None:
        if self.database.has_operation_for_source(user_id, source_result_id):
            return
        bankroll = self._bankroll_status(user, day_state)
        if bankroll.stop_reason or bankroll.stake < Decimal("1"):
            self._stop_for_limit(
                user_id,
                bankroll.stop_reason or "STOP LOSS",
                day_state,
                day_key,
            )
            return

        stake = bankroll.stake
        martingale_limited = False
        if is_martingale:
            multiplier = parse_decimal(martingale_multiplier or Decimal("1"))
            if multiplier not in {Decimal("1"), Decimal("2")}:
                raise ValueError("Multiplicador de martingale inválido.")
            requested_stake = bankroll.stake * multiplier
            remaining_loss = (bankroll.stop_loss + bankroll.result).quantize(
                Decimal("1"),
                rounding=ROUND_DOWN,
            )
            # O multiplicador não ultrapassa a banca nem o stop loss restante.
            stake = min(
                requested_stake,
                bankroll.starting_bank,
                remaining_loss,
            ).quantize(Decimal("1"), rounding=ROUND_DOWN)
            martingale_limited = stake < requested_stake
            if stake < Decimal("1"):
                self._stop_for_limit(
                    user_id,
                    "STOP LOSS (saldo restante menor que a entrada mínima)",
                    day_state,
                    day_key,
                )
                return
        if mode == "real":
            if not browser:
                raise RuntimeError("Sessão real indisponível.")
            if browser.read_balance() < stake:
                self._send(user_id, "Saldo insuficiente para a entrada; operações paradas.")
                self.stop_user(user_id)
                return

        reserved = self.database.add_operation(
            user_id=user_id,
            source_result_id=source_result_id,
            signal_origin=signal.origin,
            predicted_numbers=list(signal.candidates),
            predicted_color=signal.color,
            confidence=signal.confidence,
            stake=str(stake),
            mode=mode,
            status="placing" if mode == "real" else "pending",
            is_martingale=is_martingale,
            martingale_enabled=(
                bool(user.get("martingale_enabled")) and not is_martingale
            ),
            martingale_multiplier=str(
                user.get("martingale_multiplier") or "1.0"
            ),
        )
        if not reserved:
            return

        if mode == "real":
            try:
                if not self.settings.real_operations_enabled:
                    raise PermissionError("Operação real desativada.")
                browser.place_bet(signal.color, stake)
            except BetConfirmationUncertain:
                # O clique final pode ter chegado à plataforma. Não é seguro
                # cancelar a reserva nem tentar outra entrada automaticamente.
                self.database.mark_operation_uncertain_for_source(user_id, source_result_id)
                self._send(
                    user_id,
                    "A confirmação da entrada ficou incerta. Não farei outra tentativa "
                    "para evitar duplicidade. Confira o histórico da plataforma; "
                    "as operações foram pausadas por segurança.",
                )
                self.stop_user(user_id)
                return
            except Exception as exc:
                # Falha antes do clique final: a entrada não foi confirmada.
                # Cancela somente a reserva deste sinal e mantém o robô ativo
                # para analisar os próximos resultados/sinais.
                self.database.cancel_operation_for_source(user_id, source_result_id)
                logger.warning(
                    "Entrada não enviada para usuário %s (%s): %s. "
                    "Reserva cancelada; aguardando o próximo sinal.",
                    user_id,
                    type(exc).__name__,
                    exc,
                )
                self._send(
                    user_id,
                    f"Não foi possível enviar a entrada {signal.color} de R${stake:.0f}: {exc}. "
                    "Nenhuma confirmação foi enviada. As operações continuam; "
                    "vou aguardar o próximo sinal.",
                )
                return

            # Se o clique foi concluído mas a gravação local falhar, o estado
            # é incerto: não marcar como cancelado nem permitir repetição.
            try:
                self.database.set_operation_pending_for_source(user_id, source_result_id)
            except Exception as exc:
                logger.exception(
                    "Entrada possivelmente enviada, mas não foi possível atualizar "
                    "o banco para usuário %s.", user_id
                )
                self.database.mark_operation_uncertain_for_source(user_id, source_result_id)
                self._send(
                    user_id,
                    "A entrada pode ter sido enviada, mas houve falha ao registrar a confirmação. "
                    "As operações foram pausadas para evitar uma entrada duplicada. "
                    "Confira a plataforma antes de reiniciar.",
                )
                self.stop_user(user_id)
                return

        entry_label = (
            f"Martingale único {martingale_multiplier}x"
            f"{' (limitado pela banca/stop loss)' if martingale_limited else ''} | "
            if is_martingale
            else ""
        )
        self._send(
            user_id,
            f"{entry_label}Sinal {signal.color} | número(s) {', '.join(map(str, signal.candidates))} | "
            f"confiança histórica {signal.confidence:.1f}% | "
            f"entrada R${stake:.0f} | {'REAL' if mode == 'real' else 'SIMULAÇÃO'}.",
        )

    def _stop_for_limit(
        self,
        user_id: int,
        reason: str,
        day_state: dict[str, Any],
        day_key: str,
        *,
        scheduled: bool = False,
    ) -> None:
        self.database.update_daily_state(
            user_id,
            day_key,
            str(day_state["result"]),
            reason,
        )
        if scheduled:
            notice_key = f"{user_id}:{day_key}"
            with self._lock:
                should_notify = notice_key not in self._daily_stop_notices
                self._daily_stop_notices.add(notice_key)
            if should_notify:
                self._send(
                    user_id,
                    f"{reason} atingido. Nenhuma nova entrada será feita hoje. "
                    "O agendamento permanece ativo e a operação poderá voltar no próximo dia, "
                    "respeitando o horário configurado em /automatico.",
                )
            return
        self.database.update_user(user_id, auto_enabled=0, auto_scheduled=0)
        with self._lock:
            event = self._events.get(user_id)
            if event:
                event.set()
        self._send(user_id, f"{reason} atingido. As próximas entradas foram bloqueadas.")
