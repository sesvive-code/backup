"""Validated API input contracts."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator

class InputModel(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)

class Message(InputModel):
    role: Literal['user', 'assistant']
    content: str = Field(max_length=6000)

class Question(InputModel):
    dataset: Literal['local', 'demo'] = 'local'
    book_id: str | None = Field(default=None, max_length=64)
    question: str = Field(min_length=1, max_length=4000)
    history: list[Message] = Field(default_factory=list, max_length=6)

    @field_validator('question')
    @classmethod
    def nonempty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError('Enter a question about your ratebooks.')
        return value.strip()

class Assumptions(InputModel):
    table_days: float = Field(default=.5, ge=.01, le=1000)
    routine_days: float = Field(default=1, ge=.01, le=1000)
    test_days: float = Field(default=.5, ge=.01, le=1000)
    discovery_days: float = Field(default=3, ge=.01, le=1000)
    cutover_days: float = Field(default=3, ge=.01, le=1000)

class Assessment(InputModel):
    dataset: Literal['local', 'demo'] = 'local'
    book_id: str | None = Field(default=None, max_length=64)
    edition: int | None = None
    scenario: Literal['platform', 'upgrade', 'rollout'] = 'platform'
    source: str = Field(default='', max_length=200)
    target: str = Field(default='', max_length=200)
    team: int = Field(default=2, ge=1, le=100)
    days_per_week: float = Field(default=4, ge=.5, le=5)
    contingency: float = Field(default=25, ge=0, le=100)
    assumptions: Assumptions = Field(default_factory=Assumptions)
    confirmed: list[Literal['target', 'mapping', 'baseline', 'environments', 'rollback']] = Field(default_factory=list)

class RetrievalQuery(InputModel):
    path: str | None = Field(default=None, max_length=1000)
    question: str = Field(min_length=1, max_length=4000)
    project: str | None = Field(default=None, max_length=100)
    language: str | None = Field(default=None, max_length=30)
    symbol: str | None = Field(default=None, max_length=200)

    @field_validator('question')
    @classmethod
    def nonempty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError('Enter a search query.')
        return value.strip()
