"""
Model Client — 统一模型调用抽象层
支持 Claude / OpenAI / Gemini / 任意兼容 OpenAI 协议的自托管模型

使用方式：
    from src.ai_engine.model_client import ModelClient

    # 通过环境变量或显式参数指定 provider
    client = ModelClient.from_env()          # 读 MODEL_PROVIDER
    client = ModelClient("claude")           # 指定 claude
    client = ModelClient("openai", model="gpt-4o")

    response = client.chat("分析这场比赛...")
    result   = client.structured_chat("...", schema=MySchema)
"""

import json
import logging
import os
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Optional, Type

from tenacity import retry, stop_after_attempt, wait_exponential

logger = logging.getLogger(__name__)


# ── 数据结构 ──────────────────────────────────────────────────

@dataclass
class Message:
    role:    str   # "system" | "user" | "assistant"
    content: str


@dataclass
class ModelResponse:
    text:            str                    # 原始文本输出
    parsed:          Optional[dict] = None  # JSON 解析结果（structured_chat 时填充）
    input_tokens:    int = 0
    output_tokens:   int = 0
    model:           str = ""
    provider:        str = ""
    raw:             Any = field(default=None, repr=False)  # 原始 SDK 响应


# ── 抽象基类 ──────────────────────────────────────────────────

class BaseModelClient(ABC):
    """所有 LLM Provider 的统一接口"""

    provider_name: str = "base"

    def __init__(self, model: str, **kwargs):
        self.model = model
        self.default_kwargs = kwargs

    # ── 必须实现的接口 ────────────────────────────────────────

    @abstractmethod
    def _call(
        self,
        messages: list[Message],
        system:   Optional[str] = None,
        **kwargs,
    ) -> ModelResponse:
        """底层单次 API 调用，子类实现"""
        ...

    # ── 公共接口（调用方使用这层）────────────────────────────

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(min=2, max=30))
    def chat(
        self,
        user_message: str,
        system:       Optional[str] = None,
        history:      Optional[list[Message]] = None,
        **kwargs,
    ) -> ModelResponse:
        """
        单轮或多轮对话
        user_message: 本轮用户输入
        system:       系统提示词
        history:      历史消息（多轮对话时传入）
        """
        messages = list(history or [])
        messages.append(Message(role="user", content=user_message))

        merged = {**self.default_kwargs, **kwargs}
        resp   = self._call(messages, system=system, **merged)

        logger.debug(
            f"[{self.provider_name}:{self.model}] "
            f"in={resp.input_tokens} out={resp.output_tokens}"
        )
        return resp

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(min=2, max=30))
    def structured_chat(
        self,
        user_message: str,
        system:       Optional[str] = None,
        schema:       Optional[dict] = None,
        history:      Optional[list[Message]] = None,
        **kwargs,
    ) -> ModelResponse:
        """
        要求模型返回合法 JSON，自动解析
        schema: JSON Schema dict（仅用于 system prompt 提示，部分 provider 支持 native JSON mode）
        """
        # 在 system prompt 中注入 JSON 输出要求
        json_instruction = self._build_json_instruction(schema)
        full_system = f"{system}\n\n{json_instruction}" if system else json_instruction

        resp = self.chat(user_message, system=full_system, history=history, **kwargs)
        resp.parsed = self._parse_json(resp.text)
        return resp

    # ── 工具方法 ──────────────────────────────────────────────

    @staticmethod
    def _build_json_instruction(schema: Optional[dict]) -> str:
        base = "请严格返回合法 JSON，不要包含任何说明文字、markdown 代码块或多余内容。"
        if schema:
            base += f"\n输出必须符合以下 JSON Schema：\n{json.dumps(schema, ensure_ascii=False, indent=2)}"
        return base

    @staticmethod
    def _parse_json(text: str) -> Optional[dict]:
        """从模型输出中提取 JSON（兼容含 markdown 代码块的情况）"""
        # 去除 ```json ... ``` 包裹
        cleaned = text.strip()
        if cleaned.startswith("```"):
            lines = cleaned.split("\n")
            # 去掉首尾的 ``` 行
            cleaned = "\n".join(
                line for line in lines
                if not line.strip().startswith("```")
            )
        try:
            return json.loads(cleaned)
        except json.JSONDecodeError:
            # 尝试找到第一个 { 到最后一个 } 之间的内容
            start = cleaned.find("{")
            end   = cleaned.rfind("}") + 1
            if start != -1 and end > start:
                try:
                    return json.loads(cleaned[start:end])
                except json.JSONDecodeError:
                    pass
        logger.warning(f"JSON 解析失败，原始输出：{text[:200]}")
        return None


# ── Claude 实现 ───────────────────────────────────────────────

class ClaudeClient(BaseModelClient):
    """Anthropic Claude API 客户端"""

    provider_name = "claude"
    DEFAULT_MODEL = "claude-sonnet-4-6"

    def __init__(self, model: str = DEFAULT_MODEL, api_key: str = "", **kwargs):
        super().__init__(model, **kwargs)
        try:
            import anthropic
            self._client = anthropic.Anthropic(
                api_key=api_key or os.environ["ANTHROPIC_API_KEY"]
            )
        except ImportError:
            raise ImportError("pip install anthropic")
        except KeyError:
            raise ValueError("需要设置 ANTHROPIC_API_KEY 环境变量")

    def _call(self, messages: list[Message], system: Optional[str] = None, **kwargs) -> ModelResponse:
        import anthropic

        api_messages = [
            {"role": m.role, "content": m.content}
            for m in messages
            if m.role in ("user", "assistant")
        ]

        params = {
            "model":      self.model,
            "max_tokens": kwargs.pop("max_tokens", 2048),
            "messages":   api_messages,
        }
        if system:
            params["system"] = system
        params.update(kwargs)

        resp = self._client.messages.create(**params)
        text = resp.content[0].text if resp.content else ""

        return ModelResponse(
            text          = text,
            input_tokens  = resp.usage.input_tokens,
            output_tokens = resp.usage.output_tokens,
            model         = resp.model,
            provider      = self.provider_name,
            raw           = resp,
        )


# ── OpenAI 实现（兼容 GPT-4o / Azure / 自托管 vLLM）────────────

class OpenAIClient(BaseModelClient):
    """
    OpenAI 兼容客户端
    支持：OpenAI GPT、Azure OpenAI、本地 vLLM/Ollama（设置 base_url）
    """

    provider_name = "openai"
    DEFAULT_MODEL = "gpt-4o"

    def __init__(
        self,
        model:    str = DEFAULT_MODEL,
        api_key:  str = "",
        base_url: str = "",   # 留空=官方 OpenAI，填入可用自托管端点
        **kwargs,
    ):
        super().__init__(model, **kwargs)
        try:
            from openai import OpenAI
            init_kwargs: dict = {
                "api_key": api_key or os.getenv("OPENAI_API_KEY", ""),
            }
            if base_url:
                init_kwargs["base_url"] = base_url
            self._client = OpenAI(**init_kwargs)
        except ImportError:
            raise ImportError("pip install openai")

    def _call(self, messages: list[Message], system: Optional[str] = None, **kwargs) -> ModelResponse:
        api_messages = []
        if system:
            api_messages.append({"role": "system", "content": system})
        api_messages += [
            {"role": m.role, "content": m.content}
            for m in messages
        ]

        params = {
            "model":    self.model,
            "messages": api_messages,
        }
        params.update(kwargs)

        resp = self._client.chat.completions.create(**params)
        choice = resp.choices[0]
        text   = choice.message.content or ""

        return ModelResponse(
            text          = text,
            input_tokens  = resp.usage.prompt_tokens if resp.usage else 0,
            output_tokens = resp.usage.completion_tokens if resp.usage else 0,
            model         = resp.model,
            provider      = self.provider_name,
            raw           = resp,
        )


# ── Google Gemini 实现 ────────────────────────────────────────

class GeminiClient(BaseModelClient):
    """Google Gemini API 客户端"""

    provider_name = "gemini"
    DEFAULT_MODEL = "gemini-1.5-pro"

    def __init__(self, model: str = DEFAULT_MODEL, api_key: str = "", **kwargs):
        super().__init__(model, **kwargs)
        try:
            import google.generativeai as genai
            genai.configure(api_key=api_key or os.environ["GOOGLE_API_KEY"])
            self._genai = genai
        except ImportError:
            raise ImportError("pip install google-generativeai")
        except KeyError:
            raise ValueError("需要设置 GOOGLE_API_KEY 环境变量")

    def _call(self, messages: list[Message], system: Optional[str] = None, **kwargs) -> ModelResponse:
        model = self._genai.GenerativeModel(
            model_name         = self.model,
            system_instruction = system or "",
        )

        # 构造 Gemini 格式的 history + 最后一条 user 消息
        history = []
        for m in messages[:-1]:
            role = "model" if m.role == "assistant" else "user"
            history.append({"role": role, "parts": [m.content]})

        chat   = model.start_chat(history=history)
        result = chat.send_message(messages[-1].content)
        text   = result.text

        # Gemini token 计数（部分版本不返回 usage）
        usage = getattr(result, "usage_metadata", None)
        return ModelResponse(
            text          = text,
            input_tokens  = getattr(usage, "prompt_token_count", 0),
            output_tokens = getattr(usage, "candidates_token_count", 0),
            model         = self.model,
            provider      = self.provider_name,
            raw           = result,
        )


# ── 自定义 HTTP 端点（兜底，适配任何 OpenAI 兼容 API）──────────

class CustomHTTPClient(BaseModelClient):
    """
    通用 HTTP 客户端，适配任何符合 OpenAI Chat Completions 格式的端点
    例如：本地 Ollama、LM Studio、DeepSeek、Moonshot、智谱 GLM 等
    """

    provider_name = "custom"

    def __init__(
        self,
        model:    str,
        base_url: str,
        api_key:  str = "none",
        **kwargs,
    ):
        super().__init__(model, **kwargs)
        # 复用 OpenAI SDK 的兼容层
        try:
            from openai import OpenAI
            self._client = OpenAI(api_key=api_key, base_url=base_url)
        except ImportError:
            raise ImportError("pip install openai")
        self.base_url = base_url

    def _call(self, messages: list[Message], system: Optional[str] = None, **kwargs) -> ModelResponse:
        api_messages = []
        if system:
            api_messages.append({"role": "system", "content": system})
        api_messages += [{"role": m.role, "content": m.content} for m in messages]

        resp = self._client.chat.completions.create(
            model    = self.model,
            messages = api_messages,
            **kwargs,
        )
        text = resp.choices[0].message.content or ""
        return ModelResponse(
            text          = text,
            input_tokens  = resp.usage.prompt_tokens if resp.usage else 0,
            output_tokens = resp.usage.completion_tokens if resp.usage else 0,
            model         = self.model,
            provider      = self.provider_name,
            raw           = resp,
        )


# ── 工厂类（对外统一入口）────────────────────────────────────

# 注册表：provider 名称 → 客户端类
_REGISTRY: dict[str, type[BaseModelClient]] = {
    "claude":  ClaudeClient,
    "openai":  OpenAIClient,
    "gemini":  GeminiClient,
    "custom":  CustomHTTPClient,
    # 别名
    "anthropic": ClaudeClient,
    "gpt":       OpenAIClient,
    "gpt4":      OpenAIClient,
}


class ModelClient:
    """
    工厂入口：根据 provider 名创建对应客户端

    用法一：直接指定 provider
        client = ModelClient("claude")
        client = ModelClient("openai", model="gpt-4o-mini")
        client = ModelClient("gemini", model="gemini-1.5-flash")
        client = ModelClient("custom", model="deepseek-chat",
                             base_url="https://api.deepseek.com/v1",
                             api_key="sk-xxx")

    用法二：从环境变量读取
        # .env 中设置：
        #   MODEL_PROVIDER=openai
        #   MODEL_NAME=gpt-4o
        client = ModelClient.from_env()

    调用：
        resp = client.chat("你好")
        resp = client.structured_chat("分析赛况", schema={"type": "object", ...})
    """

    def __new__(
        cls,
        provider: str,
        model:    Optional[str] = None,
        **kwargs,
    ) -> BaseModelClient:
        provider_key = provider.lower().strip()
        if provider_key not in _REGISTRY:
            raise ValueError(
                f"未知 provider: '{provider}'，"
                f"可选: {sorted(_REGISTRY.keys())}"
            )
        client_cls = _REGISTRY[provider_key]

        # 如果没有显式传 model，使用各 provider 的默认值
        if model:
            return client_cls(model=model, **kwargs)
        else:
            return client_cls(**kwargs)

    @classmethod
    def from_env(cls) -> BaseModelClient:
        """
        从环境变量创建客户端
        必须设置：MODEL_PROVIDER
        可选设置：MODEL_NAME, MODEL_BASE_URL, MODEL_API_KEY
        """
        provider = os.getenv("MODEL_PROVIDER", "claude")
        model    = os.getenv("MODEL_NAME", "")
        base_url = os.getenv("MODEL_BASE_URL", "")
        api_key  = os.getenv("MODEL_API_KEY", "")

        kwargs: dict = {}
        if model:
            kwargs["model"] = model
        if base_url:
            kwargs["base_url"] = base_url
        if api_key:
            kwargs["api_key"] = api_key

        logger.info(f"ModelClient: provider={provider}, model={model or '(default)'}")
        return cls(provider, **kwargs)

    @classmethod
    def register(cls, name: str, client_cls: type[BaseModelClient]) -> None:
        """注册自定义 provider（扩展用）"""
        _REGISTRY[name.lower()] = client_cls
        logger.info(f"已注册自定义 provider: {name}")


# ── 快速测试 ──────────────────────────────────────────────────
if __name__ == "__main__":
    logging.basicConfig(level=logging.DEBUG)

    # ① 从环境变量读取（推荐生产用法）
    # export MODEL_PROVIDER=claude
    # export ANTHROPIC_API_KEY=sk-ant-xxx
    try:
        client = ModelClient.from_env()
        resp = client.chat(
            user_message="用一句话描述 2026 世界杯的意义",
            system="你是足球专家，回答简洁",
        )
        print(f"[{resp.provider}:{resp.model}] {resp.text}")
        print(f"tokens: {resp.input_tokens} in / {resp.output_tokens} out")
    except Exception as e:
        print(f"跳过实际调用（未配置环境变量）: {e}")

    # ② structured_chat 测试（mock，不实际调用 API）
    print("\n--- ModelClient 工厂测试 ---")
    print("可用 providers:", sorted(_REGISTRY.keys()))

    # ③ 注册自定义 provider 示例
    # ModelClient.register("deepseek", CustomHTTPClient)
    # client = ModelClient("deepseek", model="deepseek-chat",
    #                      base_url="https://api.deepseek.com/v1",
    #                      api_key=os.getenv("DEEPSEEK_API_KEY"))
