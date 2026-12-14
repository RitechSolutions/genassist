from pydantic import BaseModel


class ToolOptionsRead(BaseModel):
    tools: list[str]
