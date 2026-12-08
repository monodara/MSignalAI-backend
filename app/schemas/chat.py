# backend/app/schemas/chat.py
from pydantic import BaseModel, Field
from typing import List, Literal

class ChatMessage(BaseModel):
    sender: Literal["user", "ai"]
    text: str = Field(..., max_length=8000)

class ChatRequest(BaseModel):
    user_message: str
    chat_history: List[ChatMessage] = []

class SendMessageRequest(BaseModel):
    user_message: str = Field(..., min_length=1, max_length=4000)
    session_id: str = Field("default_session", max_length=128)
    # Previous messages of this conversation (excluding `user_message`). Only used to restore
    # context when the server has lost its in-memory session state (e.g. after a cold start).
    history: List[ChatMessage] = Field(default_factory=list, max_length=40)
