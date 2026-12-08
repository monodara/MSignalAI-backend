# backend/app/schemas/chat.py
from pydantic import BaseModel, Field
from typing import List, Dict

class ChatMessage(BaseModel):
    sender: str
    text: str

class ChatRequest(BaseModel):
    user_message: str
    chat_history: List[ChatMessage] = []

class SendMessageRequest(BaseModel):
    user_message: str = Field(..., min_length=1, max_length=4000)
    session_id: str = Field("default_session", max_length=128)
