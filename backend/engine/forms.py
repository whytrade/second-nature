"""Result forms: what a written result IS, so the app shows it as itself.

A run that writes (``runner_ai``) declares the form of its result with the
fields that form needs; code validates it here. Anything unknown or malformed
falls back to ``document`` with the text as written, so a result is never
lost to a bad shape. Files show as what they are by their content type (the
app decides: picture, video, sound, table, page); a plan is a plan proposal;
none of that passes through here.

    email     to, cc, subject, body           a message, as it will be read
    document  text (headings, lists)          a page
    answer    text (a sentence or two)        the answer itself
    table     columns, rows                   a table
    diff      text (a unified diff)           changed files, line by line

The result keeps one plain text too (``as_text``): what is searched, compared,
written back to a linked folder, and handed to the next step of a plan.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
    field_validator,
    model_validator,
)

KINDS = ("email", "document", "answer", "table", "diff")
TEXT_MAX = 20_000


class _Form(BaseModel):
    model_config = ConfigDict(extra="ignore")


class Email(_Form):
    kind: Literal["email"]
    to: list[str] = Field(default_factory=list, max_length=20)
    cc: list[str] = Field(default_factory=list, max_length=20)
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=TEXT_MAX)

    @field_validator("to", "cc", mode="before")
    @classmethod
    def _names(cls, v: Any) -> list[str]:
        items = [v] if isinstance(v, str) else (v or [])
        return [str(x).strip()[:120] for x in items if str(x).strip()]


class Document(_Form):
    kind: Literal["document"]
    text: str = Field(min_length=1, max_length=TEXT_MAX)


class Answer(_Form):
    kind: Literal["answer"]
    text: str = Field(min_length=1, max_length=600)


class Table(_Form):
    kind: Literal["table"]
    columns: list[str] = Field(min_length=1, max_length=20)
    rows: list[list[str]] = Field(min_length=1, max_length=200)

    @field_validator("columns", mode="before")
    @classmethod
    def _cols(cls, v: Any) -> list[str]:
        return [str(x).strip()[:80] for x in (v or [])]

    @field_validator("rows", mode="before")
    @classmethod
    def _rows(cls, v: Any) -> list[list[str]]:
        return [["" if c is None else str(c)[:400] for c in (r or [])] for r in (v or [])]

    @model_validator(mode="after")
    def _square(self) -> Table:
        width = len(self.columns)
        if any(len(r) != width for r in self.rows):
            raise ValueError("every row has one cell per column")
        return self


class Diff(_Form):
    kind: Literal["diff"]
    text: str = Field(min_length=1, max_length=40_000)

    @field_validator("text")
    @classmethod
    def _unified(cls, v: str) -> str:
        if "\n+++ " not in f"\n{v}" and not v.lstrip().startswith("diff --git"):
            raise ValueError("not a unified diff")
        return v


Form = Annotated[Email | Document | Answer | Table | Diff, Field(discriminator="kind")]
_adapter: TypeAdapter = TypeAdapter(Form)


def parse(raw: Any, text: str) -> dict[str, Any]:
    """The form a run declared, validated; else a document of ``text``."""
    if isinstance(raw, dict):
        try:
            return _adapter.validate_python(raw).model_dump()
        except ValidationError:
            pass
    return {"kind": "document", "text": (text or "").strip()[:TEXT_MAX] or "(empty)"}


def as_text(form: dict[str, Any]) -> str:
    """One plain text for the result (search, the reviewer, files, next steps)."""
    kind = form.get("kind")
    if kind == "email":
        head = [f"To: {', '.join(form['to'])}" if form.get("to") else "",
                f"Cc: {', '.join(form['cc'])}" if form.get("cc") else "",
                f"Subject: {form['subject']}"]  # fmt: skip
        return "\n".join([h for h in head if h] + ["", form["body"]])
    if kind == "table":
        def cell(c: str) -> str:
            return f'"{c.replace(chr(34), chr(34) * 2)}"' if any(x in c for x in ',"\n') else c

        return "\n".join(",".join(cell(c) for c in r) for r in [form["columns"], *form["rows"]])
    return str(form.get("text") or "")


def main_text(form: dict[str, Any]) -> str:
    """The words a person reads as the work (what code checks for problems):
    an email's body; a diff's added lines (not its line numbers)."""
    if form.get("kind") == "email":
        return str(form.get("body") or "")
    if form.get("kind") == "diff":
        lines = str(form.get("text") or "").splitlines()
        return "\n".join(x[1:] for x in lines if x.startswith("+") and not x.startswith("+++"))
    return as_text(form)
