"""Named contracts for root captain policy writes and express promotion."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


ReviewFloor = Literal['none', 'captain', 'preset']
REVIEW_LEVELS = {'none': 0, 'captain': 1, 'preset': 2}


def normalize_review_floor(value: str) -> ReviewFloor:
    """Legacy stored reviewer names imply a separate reviewer floor."""
    return value if value in ('none', 'captain') else 'preset'


def review_level(policy: str) -> int:
    return REVIEW_LEVELS[normalize_review_floor(policy)]


class CaptainStyleIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    captain_mode: Literal['orchestrator']
    default_review_policy: str = Field(default='captain', min_length=1, max_length=120)
    captain_can_implement: bool = False
    default_verification_scope: Literal[
        'visual_manual', 'affected_checks', 'full_integration'] = 'full_integration'
    min_verification_scope: Literal[
        'visual_manual', 'affected_checks', 'full_integration'] = 'affected_checks'
    min_review_policy: ReviewFloor = 'none'
    require_new_tests: bool = False


class RepositoryShaIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    repository: str = Field(min_length=1, max_length=4096)
    sha: str = Field(pattern=r'^[0-9a-f]{4,64}$')


class PromoteIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    sha: str | None = Field(default=None, pattern=r'^[0-9a-f]{4,64}$')
    repositories: list[RepositoryShaIn] | None = Field(default=None, min_length=1, max_length=8)
    review: str | None = Field(default=None, min_length=1, max_length=120)
    verification_scope: Literal['visual_manual', 'affected_checks', 'full_integration'] | None = None
    evidence: str = Field(default='', max_length=2000)

    @model_validator(mode='after')
    def one_sha_form(self):
        if self.sha and self.repositories:
            raise ValueError('pass sha or repositories, not both')
        names = [item.repository for item in self.repositories or []]
        if len(set(names)) != len(names):
            raise ValueError('each repository may appear once')
        return self


class SuiteRepositoryIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    repository: str = Field(min_length=1, max_length=4096)
    batch: list[str] = Field(min_length=1, max_length=128)
