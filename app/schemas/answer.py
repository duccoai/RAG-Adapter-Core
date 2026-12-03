from pydantic import BaseModel, Field, field_validator

from app.domain.profile import get_profile


class AnswerBase(BaseModel):
    answer: str
    sources: list[str] = Field(default_factory=list)
    urgency_flag: bool = False
    notices: list[str] = Field(default_factory=list)

    @field_validator("answer")
    @classmethod
    def validate_answer_length(cls, value: str) -> str:
        answer = value.strip()
        min_chars = get_profile().messages.min_answer_chars
        if len(answer) < min_chars:
            raise ValueError(
                f"Answer must contain at least {min_chars} non-whitespace characters."
            )
        return answer
    answer: str
    sources: list[str] = Field(default_factory=list)
    urgency_flag: bool = False
    notices: list[str] = Field(default_factory=list)   # Ví dụ: disclaimer đã render