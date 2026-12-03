from pydantic import BaseModel, Field, field_validator


def reject_nul(value: str) -> str:
    # O Postgres não guarda o caractere NUL: sem esta validação a requisição terminaria em 500.
    if "\x00" in value:
        raise ValueError("o texto não pode conter o caractere NUL")
    return value


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=500)

    @field_validator("question")
    @classmethod
    def no_nul(cls, value: str) -> str:
        return reject_nul(value)


class Source(BaseModel):
    document_id: str
    title: str


class AskResponse(BaseModel):
    answer: str
    sources: list[Source]
    origin: str


class DocumentRequest(BaseModel):
    doc_id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")
    title: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1, max_length=50000)

    @field_validator("title", "content")
    @classmethod
    def no_nul(cls, value: str) -> str:
        return reject_nul(value)
