from app.gpt.base import GPT
from app.gpt.cli_agent_provider import CliAgentProvider, resolve_cli_kind
from app.gpt.provider.OpenAI_compatible_provider import OpenAICompatibleProvider
from app.gpt.universal_gpt import UniversalGPT
from app.models.model_config import ModelConfig


class GPTFactory:
    @staticmethod
    def from_config(config: ModelConfig) -> GPT:
        cli_kind = resolve_cli_kind(config)
        if cli_kind:
            client = CliAgentProvider(cli_kind, model=config.model_name).get_client
            return UniversalGPT(client=client, model=config.model_name)
        client = OpenAICompatibleProvider(api_key=config.api_key, base_url=config.base_url).get_client
        return UniversalGPT(client=client, model=config.model_name)