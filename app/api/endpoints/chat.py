# backend/app/api/endpoints/chat.py
from fastapi import APIRouter, HTTPException, Query
from typing import Dict, Any, Optional
import logging

from app.services.ai_chat_service import handle_chat_message
from app.schemas.chat import SendMessageRequest

logger = logging.getLogger(__name__)

router = APIRouter()

@router.post("/send_message")
async def send_message(
    body: Optional[SendMessageRequest] = None,
    # Deprecated: query parameters are still accepted so older frontend builds keep working.
    user_message: Optional[str] = Query(None, description="Deprecated. Send `user_message` in the JSON body instead."),
    session_id: Optional[str] = Query(None, description="Deprecated. Send `session_id` in the JSON body instead."),
) -> Dict[str, Any]:
    """
    Receives a user message and returns an AI agent's response.
    The message is read from the JSON body; query parameters are a deprecated fallback.
    """
    message = body.user_message if body else user_message
    session = (body.session_id if body else None) or session_id or "default_session"

    if not message or not message.strip():
        raise HTTPException(status_code=422, detail="user_message is required.")

    # Do not log the message content, only its size.
    logger.info(f"Received user message for session {session} ({len(message)} chars)")

    try:
        ai_response = await handle_chat_message(message, session, body.history if body else None)
        return {"response": ai_response}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error handling chat message for session {session}: {e}")
        raise HTTPException(status_code=500, detail="An unexpected error occurred while processing your message.")
