"""Validated request bodies for academy administration."""

from datetime import date
from typing import Annotated, Literal

from pydantic import (
    AfterValidator, BaseModel, ConfigDict, EmailStr, Field, PositiveInt,
    SecretStr, StringConstraints, model_validator,
)

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=150)]
Code = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=50)]


class AdminInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Course(AdminInput):
    course_code: Code = Field(examples=["AI101"])
    course_name: Name = Field(examples=["AI Fundamentals"])


class Batch(AdminInput):
    course_id: PositiveInt
    batch_name: Name
    start_date: date
    end_date: date
    batch_status: Literal["ACTIVE", "INACTIVE", "COMPLETED"] = "ACTIVE"

    @model_validator(mode="after")
    def dates_in_order(self):
        if self.end_date < self.start_date:
            raise ValueError("The batch cannot end before its start date.")
        return self


class Profile(AdminInput):
    full_name: Name
    email: EmailStr
    mobile: str | None = Field(default=None, max_length=20, pattern=r"^\+?[0-9]{7,15}$")


class Trainer(Profile):
    trainer_code: Code


class Learner(Profile):
    learner_code: Code
    joining_date: date


def reject_sample(value: SecretStr) -> SecretStr:
    password = value.get_secret_value().strip()
    if not password or password.casefold() == "replace_with_your_password":
        raise ValueError("Choose a new password instead of the sample placeholder.")
    return value


AccountPassword = Annotated[
    SecretStr, Field(min_length=12, max_length=256), AfterValidator(reject_sample)
]


class NewTrainer(Trainer):
    password: AccountPassword


class NewLearner(Learner):
    password: AccountPassword


class AccountStatus(AdminInput):
    is_active: bool = Field(strict=True)


class Assignment(AdminInput):
    batch_id: PositiveInt
    start_date: date


class TrainerAssignment(Assignment):
    end_date: date | None = None


class Transfer(AdminInput):
    from_batch_id: PositiveInt
    to_batch_id: PositiveInt
    effective_date: date


class CorrectionPolicy(AdminInput):
    trainer_correction_days: int = Field(ge=0, strict=True)
