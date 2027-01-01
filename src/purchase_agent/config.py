"""Config loader: config/njt.yaml → typed settings, plus a config_hash stored on every record.
Secrets come from .env separately (Secrets) and never enter the hash.

Only the sections a milestone uses are typed; the rest load as plain dicts until their milestone.
"""

from __future__ import annotations

import hashlib
import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, SecretStr
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    YamlConfigSettingsSource,
)

ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = ROOT / "config" / "njt.yaml"


class ModelPrices(BaseModel):
    """USD per 1M tokens. Cached and cache-write rates default to the input rate."""

    model_config = ConfigDict(extra="forbid")

    input: float
    cached_input: float | None = None
    cache_write: float | None = None
    output: float


class LLMConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", protected_namespaces=())

    provider: Literal["openai"] = "openai"
    model: str | None = None
    document_model: str | None = None
    compare_model: str | None = None
    reasoning_effort: Literal["none", "minimal", "low", "medium", "high", "xhigh", "max"] | None = None
    temperature: float | None = None
    prompt_cache: Literal["explicit", "implicit", "off"] = "explicit"
    max_output_tokens: int = 4000
    pdf_detail: Literal["auto", "low", "high"] = "high"
    image_detail: Literal["auto", "low", "high", "original"] = "high"  # DEC-121: a picture of a list
    store: bool = False  # keep requests and responses on OpenAI (its dashboard's Logs)
    prices: dict[str, ModelPrices] = {}  # by model name; a call's cost uses the prices of the model it called
    web_search_usd: float = 0.01  # each web search call, beside the tokens (reasoning models: $10 per 1,000 calls)
    usd_to_inr: float | None = None


class ExtractionConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    previous_messages_context: int = 16  # DEC-060
    item_lines_per_call: int = 50  # more lines naming a processor than this: the message is read in parts (DEC-053)
    parallel_reads: int = 4  # new messages read at once in a jobs pass, each on its own (DEC-059); 1: one by one


class PricingExtrasConfig(BaseModel):
    """NJT's interim Mac and Chromebook rule (DEC-033), until their ERP logic arrives. Off → that
    kind goes to Ask NJT."""

    model_config = ConfigDict(extra="forbid")

    mac: bool = True
    chromebook: bool = True


class PricingConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    master_path: Path = Path("data/raw/pricing/roce/Master Quotation Sheet.xlsx")
    template_path: Path = Path("data/raw/pricing/roce/NJ Quotation Template - ROCE.xlsx")
    sheet_dir: Path = Path("data/raw/pricing/legacy/")
    master_sheet_id: str | None = None
    template_sheet_id: str | None = None
    rules_confirmed: bool = False
    tolerance_pct: float = 5
    target_includes_gst: bool = True
    cash_gst_factor: float = 1.09  # DEC-054: a cash price counts at × this against the GST-inclusive quote
    gst_compare_divisors: dict[str, float] = {"cash": 1.0, "plus_gst": 1.0, "plus_gst_9": 1.0, "plus_gst_18": 0.923729,
                                              "incl_gst": 1.09, "unknown": 1.0}
    priced_brands: list[str] | Literal["all"] = ["Dell", "HP", "Lenovo"]  # "all": every brand (DEC-214)
    ram_ddr4_from_gen: int = 6
    ram_ddr5_from_gen: int = 13
    ddr4_and_ddr5_gens: list[int] = [12, 13]  # DEC-168: these take DDR4 or DDR5, both valid (each at its own rate)
    storage_ssd_sizes_gb: list[float] = [128, 240, 256, 480, 512]
    storage_hdd_sizes_gb: list[float] = [160, 320, 500, 750, 1000]
    storage_250_ssd_from_gen: int = 10
    extras: PricingExtrasConfig = PricingExtrasConfig()
    ask_gst_terms: bool = True
    ask_gst_rate: bool = True  # PUR-CR-024: "900+" or "GST extra": ask whether 9% or 18%
    ram_type_rule: Literal["sheet_gen_rule"] = "sheet_gen_rule"
    below_8th_untyped_ram: Literal[
        "price_both_then_ask", "assume_ddr3", "assume_ddr4", "always_ask"
    ] = "price_both_then_ask"
    storage_512_label: Literal["ssd_when_ssd_or_unknown", "plain_when_hdd_or_unknown"] = (
        "ssd_when_ssd_or_unknown"
    )
    missing_cpu_gen: Literal["ask", "use_generic_row"] = "ask"
    ryzen_as_intel: dict[str, dict[str, tuple[str, int]]] = {}  # DEC-122: device → Ryzen tier → (Intel tier, gen)
    missing_screen: Literal["sheet_blank", "ask"] = "ask"
    unknown_device_type: Literal["laptop", "ask"] = "ask"
    brand_from_model: bool = True
    device_from_model: bool = True
    upgrade_policy: Literal["full_value", "cap_at_requirement"] = "full_value"
    condition_attribute_pricing: Literal["none"] = "none"
    plausible_unit_price_inr: tuple[int, int] = (3000, 150000)
    # DEC-094: a price that doesn't say per piece or for the lot: per piece below the first, for the lot above the
    # second, asked between them; null switches it off (always asked)
    price_kind_by_size_inr: tuple[int, int] | None = (20000, 50000)
    # DEC-137: between the two, assume per piece (assume) or ask (ask, DEC-094 as before); a price read per piece there
    # is read for the lot only when that gives at least lot_reading_min_unit_inr a piece and per piece would be more
    # than lot_reading_over_target times the target
    price_kind_in_band: Literal["assume", "ask"] = "assume"
    lot_reading_min_unit_inr: int = 8000
    lot_reading_over_target: float = 2.0
    a_plus_is_grade_a: bool = True  # DEC-139: "A+", "A++", "A+++ condition" are Grade A
    screen_from_model: bool = True  # DEC-138: no screen written, the model's one size from its specs, before asking
    price_shorthand_k_threshold: int = 1000


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        yaml_file=CONFIG_PATH, yaml_file_encoding="utf-8", extra="allow"
    )

    llm: LLMConfig
    extraction: ExtractionConfig
    pricing: PricingConfig
    senders: dict[str, Any] = {}
    versions: dict[str, Any]

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        # YAML only for now; .env secrets join when a milestone needs them (A4/A5).
        return (init_settings, YamlConfigSettingsSource(settings_cls))

    @property
    def config_hash(self) -> str:
        canonical = json.dumps(self.model_dump(mode="json"), sort_keys=True, default=str)
        return hashlib.sha256(canonical.encode()).hexdigest()[:12]

    @property
    def pipeline_version(self) -> str:
        return str(self.versions["pipeline_version"])

    def staff_senders(self) -> set[str]:
        """NJT's own senders in exported chats: senders.njt_senders and the names in senders.njt_senders_file, a local
        file kept out of the repo (no names in tracked files). Lines starting with # are notes."""
        names = set(self.senders.get("njt_senders") or [])
        path = self.senders.get("njt_senders_file")
        if path and (ROOT / path).exists():
            names |= {line.strip() for line in (ROOT / path).read_text(encoding="utf-8").splitlines()
                      if line.strip() and not line.lstrip().startswith("#")}
        return names


class Secrets(BaseSettings):
    """API keys from .env (or the environment). Kept out of Settings so they never enter config_hash."""

    model_config = SettingsConfigDict(env_file=ROOT / ".env", env_file_encoding="utf-8", extra="ignore")

    openai_api_key: SecretStr | None = None
    google_sa_json: str | None = None  # path to the service account's JSON key (outputs.google_service_account_json_env)
    agent_sending_enabled: bool = False  # the kill switch's .env half (AGENT_SENDING_ENABLED); the Control tab is the other
    allowed_test_recipients: str | None = None  # DEC-131: test numbers, comma-separated, beside channel.allowed_test_recipients:
    # the ones that get messages while channel.live_sending is off; here, real numbers stay out of the repo
    meta_access_token: SecretStr | None = None  # DEC-124: the system user's permanent token for Meta's Cloud API
    meta_app_secret: SecretStr | None = None  # DEC-124: the Meta app's secret; webhooks signed with it are kept, no others
    meta_verify_token: SecretStr | None = None  # DEC-124: our string Meta sends back when the webhook URL is checked
    # The data capture's upload key for Vero's bucket (logging design, 23 Nov): write-only, no delete; without it the
    # shipper uses the machine's own role
    capture_aws_access_key_id: SecretStr | None = None
    capture_aws_secret_access_key: SecretStr | None = None
    capture_ship_enabled: bool = False  # serve uploads the capture only where this is true (the agent's server):
    # a laptop's or a test number's runs record locally and never reach the bucket
    erp_url: str | None = None  # 26 Nov: NJT's ERP (Frappe), for reading only (njt/erp.py); an API key and secret, or a login
    erp_api_key: SecretStr | None = None
    erp_api_secret: SecretStr | None = None
    erp_username: SecretStr | None = None
    erp_password: SecretStr | None = None
    erp_mcp_api_key: SecretStr | None = None  # NJT's internal MCP key: the ERP's pricing API takes it too (DEC-209)
    whatsapp_inbox_relay_key: SecretStr | None = None  # X-NJ-Relay-Key for nj_features.whatsapp_inbox bridge


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


@lru_cache(maxsize=1)
def get_secrets() -> Secrets:
    return Secrets()
