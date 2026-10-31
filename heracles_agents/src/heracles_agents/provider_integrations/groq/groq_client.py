from typing import Literal, Optional

from openai import OpenAI
from pydantic import BaseModel, Field, PrivateAttr, SecretStr
from pydantic_settings import BaseSettings


class GroqClientConfig(BaseSettings):
    client_type: Literal["groq"]
    timeout: int = 30
    base_url: Optional[str] = Field(default="https://api.groq.com/openai/v1")
    auth_key: SecretStr = Field(alias="HERACLES_GROQ_API_KEY", exclude=True)
    _client: object = PrivateAttr()

    def __init__(self, **data):
        super().__init__(**data)
        self._client = OpenAI(
            api_key=self.auth_key.get_secret_value(),
            base_url=self.base_url,
            timeout=self.timeout
        )

    def call(self, model_info, tools, response_format, messages):
        match response_format:
            case "text":
                fmt = None  # Groq doesn't require explicit format for text
            case "json":
                fmt = {"type": "json_object"}
            case BaseModel():
                fmt = response_format
            case _:
                raise ValueError(
                    f"Unknown response_format requested for LLM: {response_format}"
                )

        # Build the request kwargs
        request_kwargs = {
            "model": model_info.model,
            "temperature": model_info.temperature,
            "messages": messages,
        }

        # Add optional parameters
        if tools:
            request_kwargs["tools"] = tools

        if fmt:
            request_kwargs["response_format"] = fmt

        # Make the API call
        response = self._client.chat.completions.create(**request_kwargs)
        
        return response
