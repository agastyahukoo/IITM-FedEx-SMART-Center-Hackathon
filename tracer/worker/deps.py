from dataclasses import dataclass

from tracer.model.client import ModelClient
from tracer.model.prompts import PromptLibrary
from tracer.playbooks.registry import PlaybookRegistry


@dataclass
class Deps:
    registry: PlaybookRegistry
    model: ModelClient
    prompts: PromptLibrary
