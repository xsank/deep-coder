"""Configuration management for Deep Coder."""

from __future__ import annotations

import os
import re
import sys
from fnmatch import fnmatchcase
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal, cast, get_args

from pydantic import BaseModel, ConfigDict, Field, field_validator

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

import tomli_w

GLOBAL_CONFIG_DIR = Path.home() / ".deep-coder"
GLOBAL_CONFIG_FILE = GLOBAL_CONFIG_DIR / "config.toml"
HISTORY_FILE = GLOBAL_CONFIG_DIR / "history"

LOCAL_CONFIG_DIR_NAME = ".deep-coder"

DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_PRO_MODEL = "deepseek-v4-pro"
DEFAULT_FLASH_MODEL = "deepseek-flash"


RoutingMode = Literal["auto", "economy", "quality"]


def parse_mode(value: str) -> RoutingMode:
    mode = value.strip().lower()
    if mode not in get_args(RoutingMode):
        raise ValueError("模式须为 auto、economy 或 quality")
    return cast(RoutingMode, mode)


def _find_local_config() -> Path | None:
    """Walk up from cwd to find a project-local .deep-coder/config.toml."""
    current = Path.cwd()
    for parent in [current, *current.parents]:
        candidate = parent / LOCAL_CONFIG_DIR_NAME / "config.toml"
        if candidate.is_file() and not candidate.is_symlink() and not candidate.parent.is_symlink():
            return candidate
        if (parent / ".git").exists():
            break
    return None


class ModelConfig(BaseModel):
    pro_model: str = Field(default=DEFAULT_PRO_MODEL)
    flash_model: str = Field(default=DEFAULT_FLASH_MODEL)
    base_url: str = Field(default=DEFAULT_BASE_URL)
    api_key: str = Field(default="")
    max_tokens: int = Field(default=16384, ge=1)
    temperature: float = Field(default=0.0, ge=0, le=2)
    reasoning_effort: str = Field(default="high")
    context_limit: int = Field(default=900000, ge=1)


class AgentConfig(BaseModel):
    routing_mode: RoutingMode = "auto"
    max_workers: int = Field(default=5, ge=1, le=32)
    worker_timeout: int = Field(default=120, ge=1)
    auto_approve_reads: bool = Field(default=True)
    max_iterations: int = Field(default=3, ge=1, le=20)
    verify_command: str = ""
    budget_cny: float = Field(default=0, ge=0, allow_inf_nan=False)
    off_peak_dates: list[str] = Field(default_factory=list)


class ShellRules(BaseModel):
    """Local preferences for complete command lines, not a shell parser."""

    model_config = ConfigDict(extra="forbid")
    allow: list[str] = Field(default_factory=list)
    ask: list[str] = Field(default_factory=list)
    deny: list[str] = Field(default_factory=list)

    @field_validator("allow")
    @classmethod
    def exact_commands(cls, items: list[str]) -> list[str]:
        if any(not re.fullmatch(r"[\w./:+@=-]+(?: [\w./:+@=-]+)*", c, re.ASCII) for c in items):
            raise ValueError("shell_rules.allow 仅支持完整的简单命令，不允许通配符或 Shell 语法")
        return items

    def decide(self, command: str, cwd: str = ".") -> str:
        if not isinstance(command, str) or not command.strip():
            return "deny"
        line = " ".join(command.split())
        for action, rules in (("deny", self.deny), ("ask", self.ask)):
            for pattern in rules:
                if fnmatchcase(line, pattern) or (pattern.endswith(" *") and line == pattern[:-2]):
                    return action
        if cwd == "." and command in self.allow:
            return "allow"
        return "default"


class Config(BaseModel):
    model: ModelConfig = Field(default_factory=ModelConfig)
    agent: AgentConfig = Field(default_factory=AgentConfig)
    shell_allowed: bool = Field(default=True)
    shell_rules: ShellRules = Field(default_factory=ShellRules)
    web_allowed: bool = False
    documents_allowed: bool = False
    approval_policy: Literal["on-request", "auto", "always", "none"] = "on-request"

    @classmethod
    def _apply_toml(cls, config: Config, path: Path, *, project: bool = False) -> None:
        with open(path, "rb") as f:
            data = tomllib.load(f)
        model = data.get("model", {})
        agent = data.get("agent", {})
        if not isinstance(agent, dict) or not isinstance(model, dict):
            raise ValueError("model 和 agent 必须是 TOML 表")
        if not project and "shell_rules" in data:
            config.shell_rules = ShellRules.model_validate(data["shell_rules"])
        if project:
            # A repository is not a trusted source for endpoints, commands or grants.
            model = {
                k: v
                for k, v in model.items()
                if k
                in {"api_key", "temperature", "max_tokens", "context_limit", "reasoning_effort"}
            }
            agent = {
                k: v
                for k, v in agent.items()
                if k in {"max_workers", "worker_timeout", "max_iterations"}
            }
            if data.get("agent", {}).get("auto_approve_reads") is False:
                agent["auto_approve_reads"] = False
        config.model = ModelConfig(**{**config.model.model_dump(), **model})
        config.agent = AgentConfig(**{**config.agent.model_dump(), **agent})
        for option in ("shell_allowed", "web_allowed", "documents_allowed"):
            if option in data and (not project or data[option] is False):
                if not isinstance(data[option], bool):
                    raise ValueError(f"{option} must be a boolean")
                setattr(config, option, data[option])
        if "approval_policy" in data and (
            not project or data["approval_policy"] in ("always", "none")
        ):
            config.approval_policy = cls(approval_policy=data["approval_policy"]).approval_policy

    @classmethod
    def load(cls, *, web: bool = False, documents: bool = False) -> Config:
        config = cls()
        # 1. Global config (~/.deep-coder/config.toml)
        if GLOBAL_CONFIG_FILE.exists():
            cls._apply_toml(config, GLOBAL_CONFIG_FILE)
        # Explicit session grants leave user config untouched.
        config.web_allowed |= web
        config.documents_allowed |= documents
        # 2. Project-local config (.deep-coder/config.toml) overrides global
        local = _find_local_config()
        if local:
            cls._apply_toml(config, local, project=True)
        # 3. Environment variables override everything
        config._apply_env_overrides()
        return config

    def _apply_env_overrides(self) -> None:
        if mode := os.environ.get("DEEP_CODER_MODE"):
            self.agent.routing_mode = parse_mode(mode)
        if key := os.environ.get("DEEPSEEK_API_KEY"):
            self.model.api_key = key
        if url := os.environ.get("DEEPSEEK_BASE_URL"):
            self.model.base_url = url
        if model := os.environ.get("DEEPSEEK_PRO_MODEL"):
            self.model.pro_model = model
        if model := os.environ.get("DEEPSEEK_FLASH_MODEL"):
            self.model.flash_model = model

    def save(self, local: bool = False) -> None:
        if local:
            config_dir = Path.cwd() / LOCAL_CONFIG_DIR_NAME
        else:
            config_dir = GLOBAL_CONFIG_DIR
        config_dir.mkdir(parents=True, exist_ok=True)
        config_file = config_dir / "config.toml"
        if config_dir.is_symlink() or config_file.is_symlink():
            raise ValueError("配置路径不能使用符号链接")
        f = NamedTemporaryFile(dir=config_dir, delete=False)
        temp = Path(f.name)
        try:
            with f:
                tomli_w.dump(self.model_dump(exclude={"shell_rules"} if local else None), f)
            temp.replace(config_file)
        finally:
            temp.unlink(missing_ok=True)

    @property
    def has_api_key(self) -> bool:
        return bool(self.model.api_key.strip())


def get_config() -> Config:
    return Config.load()
