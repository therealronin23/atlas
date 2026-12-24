"""
Aislamiento de entorno para la suite de tests.

Limpia keys de proveedores externos antes de cada test para evitar que un
test descuidado golpee APIs reales si el shell del usuario tiene `.env`
cargado. La proteccion del InferenceHub (deteccion de PYTEST_CURRENT_TEST)
sigue activa como segunda barrera.
"""

from __future__ import annotations

import ipaddress
import socket
from typing import Generator

import pytest

from atlas.core.git_env import _GIT_HOOK_ENV_VARS


_EXTERNAL_API_KEYS = (
    "GROQ_API_KEY",
    "OPENROUTER_API_KEY",
    "TOGETHERAI_API_KEY",
    "GEMINI_API_KEY",
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    # Added 2026-05-27 with Hermes-Agent twin (ADR-026)
    "NVIDIA_API_KEY",
    "HF_TOKEN",
    # 2026-08-05: las claves NUMERADAS del `account_pool` se escapaban del
    # scrubbing. Un test que llegara al camino del pool podía coger una clave
    # REAL del .env del operador y hacer una llamada REAL — justo lo que esta
    # lista existe para impedir. NVIDIA declara hasta la 8, OpenRouter la 2.
    "OPENROUTER_API_KEY_2",
    *[f"NVIDIA_API_KEY_{i}" for i in range(2, 9)],
)

# Hermes REST: tests usan mock in-memory salvo tests explicitos de integracion.
# ATLAS_HERMES_LOCAL (takeover local con VPS pausado) tambien se aisla: el .env
# de produccion lo trae a 1 y cambiaria la conducta de los tests de delegacion.
_HERMES_ENV_KEYS = (
    "HERMES_BASE_URL",
    "HERMES_API_KEY",
    "HERMES_KANBAN_TRANSPORT",
    "ATLAS_HERMES_LOCAL",
)

# Mode overrides: si el shell del usuario tiene .env cargado con
# ATLAS_*_MODE=auto, eso anula el `mode=...` que cada test pasa al constructor
# de InferenceHub/LiteLLMEmbedder/SLMClassifier. Borrarlos garantiza que los
# tests con mode="live"/"stub" sigan siendo deterministas.
_MODE_OVERRIDES = (
    "ATLAS_INFERENCE_MODE",
    "ATLAS_EMBEDDING_MODE",
    "ATLAS_SLM_CLASSIFIER_MODE",
)

# Autonomía (ADR-039/040): el .env de producción trae ATLAS_DECIDER=autonomous
# y el cron activo — y `import litellm` hace load_dotenv() del CWD, así que esas
# claves se cuelan en os.environ de pytest. Los tests asumen HumanDecider
# (paridad HITL) salvo que cada test fije lo contrario.
_AUTONOMY_ENV_KEYS = (
    "ATLAS_DECIDER",
    "ATLAS_MAINTENANCE_SCHEDULER",
    "ATLAS_MAINTENANCE_POLL_S",
)

# ADR-077 (2026-07-25): el .env de producción activó ATLAS_SECURITY_COUNCIL_GATE=1
# DESPUÉS de que este fichero se escribiera -- mismo mecanismo de fuga que
# _AUTONOMY_ENV_KEYS de arriba (import litellm -> load_dotenv() del CWD). Sin
# esto, 12 tests que no stubean scan_fn/audit_fn (test_authorization.py,
# test_cold_update_decider.py, test_maintenance_adopter.py,
# test_reversible_mutations.py) ven el gate real activarse a mitad de suite y
# el auditor LLM sin claves alcanzables falla cerrado -- cambia veredictos
# Allow/Deny que esos tests ya verifican sin esperar el gate.
_SECURITY_COUNCIL_ENV_KEYS = ("ATLAS_SECURITY_COUNCIL_GATE",)

# Guardia anti-recursión (041f3972, 2026-07-09): puesta en el entorno real
# cuando ESTA suite corre dentro del propio lazo de auto-build. Un test que
# ejercite self_build_tick/similares con fakes, sin limpiarla, ve un corte
# silencioso (status=nested_run_guard) en vez del comportamiento que espera
# — gap real que dejó 2 tests rotos en silencio 6 días (ver
# tests/test_maintenance_autoloop.py, fixture `orch`). Limpia por defecto
# aquí; un test que SÍ quiera probar el guard puede seguir haciendo su
# propio monkeypatch.setenv("ATLAS_NESTED_TEST_RUN", "1") en el cuerpo del
# test (corre después de este autouse).
_NESTED_TEST_RUN_ENV_KEYS = ("ATLAS_NESTED_TEST_RUN",)

# 2026-07-30: tres flags de tick opt-in añadidos al .env de producción esta
# misma sesión (provider_status, provider_discovery, workbench_compliance_review)
# nunca se sumaron aquí -- mismo mecanismo de fuga que _AUTONOMY_ENV_KEYS. Se
# quedó sin efecto ~2 semanas porque una regresión aparte (5da5f5f, 2026-07-16)
# eliminó el load_dotenv() de inference_hub.py sin que nada lo notara; al
# restaurarlo (tests/test_inference_hub_dotenv.py) estos tres flags empezaron
# a colarse de verdad y rompieron test_maintenance_provider_discovery_tick.py
# (que asume "first run" == flag nunca visto) y
# TestProviderSmokeTick::test_runs_and_classifies_providers.
_MAINTENANCE_TICK_FLAG_KEYS = (
    "ATLAS_PROVIDER_STATUS",
    "ATLAS_PROVIDER_DISCOVERY",
    "ATLAS_WORKBENCH_COMPLIANCE_REVIEW",
    # ADC-WO-108 (2026-07-30): añadido A LA VEZ que el tick, no después --
    # olvidarlo es exactamente el fallo cometido con los tres de arriba.
    "ATLAS_ENGINEERING_REVIEW",
)
_OFFLINE_TEST_PUBLIC_IP = "93.184.216.34"
_OFFLINE_TEST_PUBLIC_IP6 = "2606:4700:4700::1111"
# Solo estos hosts reciben DNS determinista: son los que los tests con
# fetcher inyectado ejercitan tras el gate SSRF. Todo lo demás conserva
# resolución real: una fixture global rompió la descarga real del modelo
# FastEmbed en CI (6 ConnectTimeout, PR #54, SYNC-D28).
_DETERMINISTIC_DNS_HOSTS = frozenset({
    "api.github.com",
    "hn.algolia.com",
    "export.arxiv.org",
    "raw.githubusercontent.com",
    "registry.npmjs.org",
    "api.apis.guru",
    "example.com",
    "example.org",
})


@pytest.fixture(autouse=True)
def _isolate_git_hook_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in _GIT_HOOK_ENV_VARS:
        monkeypatch.delenv(var, raising=False)


@pytest.fixture(autouse=True)
def _never_probe_the_real_kanban_board(monkeypatch: pytest.MonkeyPatch) -> None:
    """La suite NO interroga el tablero Hermes real del operador.

    Desde 2026-07-31 `collect_reality()` sondea Hermes en vivo (antes
    `live_verified` era una constante `False`). Eso convirtió cualquier test que
    llame a `collect_reality()` sin inyectar sonda en un test que ejecuta el
    kanban de verdad — con su entrada en el log Merkle y su dependencia de la
    máquina que lo corra.

    El scrubbing de `_HERMES_ENV_KEYS` de abajo NO basta, y el motivo es fino:
    `_reset_provider_status` (autouse, más abajo) importa `inference_hub`, que
    hace `load_dotenv()` en tiempo de import. En el test donde ese import ocurre
    por primera vez, el `.env` REPUEBLA `HERMES_KANBAN_TRANSPORT` *después* de
    que este fixture lo haya borrado. Cortar aquí, en la sonda misma, no depende
    del orden de los fixtures ni del de los tests.

    Se sustituye por un `False` DETERMINISTA en vez de por algo que lance:
    `hermes_probe` atrapa toda excepción para ser fail-honest, así que una
    sonda que reventara acabaría como "desconocido" silencioso. Un test que
    necesite un tablero vivo debe inyectar `hermes_reachable=` y decirlo.
    """
    monkeypatch.setattr(
        "atlas.core.reality_live._default_hermes_reachable", lambda: False, raising=True
    )


@pytest.fixture(autouse=True)
def _isolate_external_api_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        *_EXTERNAL_API_KEYS,
        *_HERMES_ENV_KEYS,
        *_MODE_OVERRIDES,
        *_AUTONOMY_ENV_KEYS,
        *_SECURITY_COUNCIL_ENV_KEYS,
        *_NESTED_TEST_RUN_ENV_KEYS,
        *_MAINTENANCE_TICK_FLAG_KEYS,
    ):
        monkeypatch.delenv(key, raising=False)
    # Pending approvals HMAC (tests; no secretos reales)
    monkeypatch.setenv("ATLAS_PENDING_HMAC_KEY", "test-pending-hmac-key")
    # 2026-07-03: default_embedder() cambió a fastembed (semántico, carga un
    # modelo ONNX real) — sin esto, cada test que active Gate D o construya
    # un LessonRecaller sin embedder explícito cargaría el modelo real,
    # ralentizando la suite entera sin necesidad (estos tests verifican
    # CABLEADO, no calidad semántica). Un test concreto que SÍ quiera probar
    # el semántico real puede seguir haciendo su propio
    # monkeypatch.setenv("ATLAS_EMBEDDER", "fastembed") dentro del test.
    monkeypatch.setenv("ATLAS_EMBEDDER", "stub")


def _capture_declared_provider_status() -> dict[str, object]:
    """Estado DECLARADO de cada proveedor, leído una sola vez antes de que
    ningún test pueda mutarlo. Es la única forma de distinguir "el hub lo
    degradó al fallar" de "el catálogo lo declara caído"."""
    from atlas.core.inference_hub import DEFAULT_PROVIDERS

    return {p.name: p.status for p in DEFAULT_PROVIDERS}


_DECLARED_PROVIDER_STATUS = _capture_declared_provider_status()


@pytest.fixture(autouse=True)
def _reset_default_providers_state() -> None:
    """`DEFAULT_PROVIDERS` es una lista de `Provider` mutables a nivel de
    módulo -- `InferenceHub` actualiza `status`/`last_used`/`error_count`
    in-place (diseño correcto para un daemon de un solo proceso de larga
    vida, ver `inference_hub.py`). En la suite, cientos de tests comparten
    los MISMOS objetos `Provider` sin copiar; el primer test que dispare una
    llamada real o stub deja `status=OK`/`last_used` poblado para el resto
    de la sesión de pytest. Descubierto 2026-07-30 al restaurar
    `load_dotenv()` en `inference_hub.py` (la regresión de 5da5f5f llevaba
    ~2 semanas enmascarando esto sin querer): 5 tests de
    `test_maintenance_provider_discovery_tick.py`/`test_self_improvement_wiring.py`
    fallaban SOLO en combinación con otros tests, nunca en aislamiento.

    2026-08-05: reponía `status=OK` a TODOS, lo que borraba un `DOWN`
    DECLARADO en el catálogo (`nvidia_glm`/`nvidia_mistral_medium`, degradados
    tras días de smoke muerto). Confundía dos cosas distintas: el estado de
    RUNTIME que el hub muta, y la declaración del catálogo. Ahora se restaura
    cada proveedor a SU estado declarado, capturado una vez al importar.
    """
    from atlas.core.inference_hub import DEFAULT_PROVIDERS

    for provider in DEFAULT_PROVIDERS:
        provider.status = _DECLARED_PROVIDER_STATUS[provider.name]
        provider.last_used = None
        provider.error_count = 0


@pytest.fixture(autouse=True)
def _tests_use_deterministic_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep injected-fetch tests deterministic regardless of runner DNS.

    ``SSRFBridge`` deliberately fails closed on private/reserved resolutions.
    Most unit tests inject their fetcher and intend to exercise parsing or
    policy after that gate, so the gate must not depend on what the host
    resolver happens to return: CI runners resolved ``api.github.com`` to
    127.0.0.2 and fake-IP resolvers answer in 198.18.0.0/15, both of which
    the bridge correctly blocks (21 core failures on PR #52/#53, 2026-12-24).
    Supply a public fixture address only for the allowlisted hosts that
    injected-fetch tests exercise (``_DETERMINISTIC_DNS_HOSTS`` and
    ``*.example``); every other hostname keeps real resolution, because a
    global fixture broke FastEmbed's real model download in CI
    (SYNC-D28). IP literals, ``*.local`` and the
    empty host keep real resolution; ``localhost`` (any case, trailing
    dot) and ``*.localhost`` resolve to the loopback fixture address,
    because fake-IP resolvers answer even ``localhost.`` outside loopback;
    ``*.invalid`` raises ``gaierror`` so tests that
    assert DNS failure (e.g. ``test_dns_failure_failclosed_not_a_crash``)
    keep failing closed deterministically instead of egressing to the
    fixture address. Tests that patch DNS themselves still take
    precedence. Production SSRF checks are unchanged.
    """
    real_getaddrinfo = socket.getaddrinfo

    def _fixture_getaddrinfo(host: object, port: object, *args: object, **kwargs: object):
        name: str | None = None
        if isinstance(host, bytes):
            try:
                name = host.decode("ascii")
            except UnicodeDecodeError:
                name = None
        elif isinstance(host, str):
            name = host
        if name is not None:
            normalized = name.rstrip(".").lower()
            if normalized == "invalid" or normalized.endswith(".invalid"):
                raise socket.gaierror(-2, f"Name or service not known: {name}")
            if normalized == "localhost" or normalized.endswith(".localhost"):
                port_num = port if isinstance(port, int) else 0
                return [
                    (
                        socket.AF_INET,
                        socket.SOCK_STREAM,
                        socket.IPPROTO_TCP,
                        "",
                        ("127.0.0.1", port_num),
                    )
                ]
            local = normalized == "" or normalized.endswith(".local")
            deterministic = (
                normalized in _DETERMINISTIC_DNS_HOSTS
                or normalized.endswith(".example")
            )
            if not local and deterministic:
                try:
                    ipaddress.ip_address(normalized)
                except ValueError:
                    if isinstance(port, int):
                        port_num = port
                    elif isinstance(port, str):
                        try:
                            port_num = socket.getservbyname(port)
                        except OSError:
                            return real_getaddrinfo(host, port, *args, **kwargs)
                    else:
                        port_num = 0
                    family = args[0] if args else kwargs.get("family", 0)
                    if family == socket.AF_INET6:
                        return [
                            (
                                socket.AF_INET6,
                                socket.SOCK_STREAM,
                                socket.IPPROTO_TCP,
                                "",
                                (_OFFLINE_TEST_PUBLIC_IP6, port_num, 0, 0),
                            )
                        ]
                    return [
                        (
                            socket.AF_INET,
                            socket.SOCK_STREAM,
                            socket.IPPROTO_TCP,
                            "",
                            (_OFFLINE_TEST_PUBLIC_IP, port_num),
                        )
                    ]
        return real_getaddrinfo(host, port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", _fixture_getaddrinfo)


@pytest.fixture(autouse=True)
def _no_real_dep_scout(monkeypatch: pytest.MonkeyPatch) -> None:
    """El _dep_cycle del scheduler consulta PyPI y dispara ValidationRunner
    (pytest+mypy reales) cuando hay bump disponible. En tests eso es red real
    + suite recursiva (cuelgue 2026-06-12). Scout nulo por defecto; cada test
    inyecta su fake vía ``orch._maintenance_dep_scout`` si ejercita el ciclo.
    test_dep_scout.py construye DepScout directamente y no pasa por aquí."""
    from types import SimpleNamespace

    from atlas.core.orchestrator import Orchestrator

    def _stub(self: Orchestrator) -> object:
        if self._maintenance_dep_scout is None:
            self._maintenance_dep_scout = SimpleNamespace(discover=lambda: [])
        return self._maintenance_dep_scout

    monkeypatch.setattr(Orchestrator, "maintenance_dep_scout", _stub)


@pytest.fixture(autouse=True)
def _reset_governance_singleton() -> "Generator[None, None, None]":
    """
    Garantia por test: GovernanceL0._instance nunca se cuela de un test al
    siguiente. El Orchestrator llama a GovernanceL0.initialize() en su
    constructor; si _instance ya no es None, el singleton se reutiliza con la
    config del test anterior — fuente de fallos no deterministas en
    test_pending_integrity y test_orchestrator_pipeline_d.

    La fixture limpia ANTES del test (setup) y DESPUES (teardown) para cubrir
    ambas direcciones de contaminacion. Tests que ejercen GovernanceL0
    directamente siguen pudiendo llamar a initialize() sin problema — la primera
    llamada en cada test encontrara _instance == None.

    Por que autouse y no solo en conftest de cada modulo: el singleton es
    global; hay que limpiarlo en TODOS los tests, no solo los que usan
    Orchestrator explicitamente.

    Se limpia CON el orquestador cacheado de la CLI (`cli._orch`), y no puede
    ser de otro modo: son dos globales acopladas —el constructor del
    orquestador inicializa el singleton y sus metodos luego lo piden con
    get_instance()— y limpiar solo una deja un orquestador vivo apuntando a un
    singleton borrado. Detectado el 2026-08-10 por el smoke test de la
    superficie de operador: `atlas health` moria con "GovernanceL0 no
    inicializado" solo si `atlas status` habia corrido antes en el mismo
    proceso.
    """
    import atlas.governance.governance_l0 as _g

    def _limpiar() -> None:
        _g.GovernanceL0._instance = None
        import sys

        cli = sys.modules.get("atlas.interfaces.cli")
        if cli is not None:
            cli._orch = None

    _limpiar()
    yield
    _limpiar()
