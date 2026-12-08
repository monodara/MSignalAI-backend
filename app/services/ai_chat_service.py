# backend/app/services/ai_chat_service.py
import logging
import json # Re-add import json
from typing import Dict, Any, List, Optional
from fastapi import HTTPException
from google import genai
from pydantic import BaseModel, Field

# LangChain imports
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain.agents import create_agent
from langchain.tools import tool # Decorator for creating tools
from langgraph.checkpoint.memory import InMemorySaver
from langchain_core.messages import HumanMessage, AIMessage, SystemMessage # Added for clarity in prompt

from app.config.settings import GEMINI_API_KEY
from app.services.gemini_formatter import client # Re-use the Gemini client
from app.services.stock_state_service import get_stock_state_for_analysis
from app.services.ai_agent_service import analyze_stock_with_gemini
from app.services.price_service import search_stock_service # <--- NEW IMPORT

logger = logging.getLogger(__name__)

# Initialize Gemini client (re-using the one from gemini_formatter)
# This client is used for direct genai calls, but LangChain will use ChatGoogleGenerativeAI
# gemini_client = client # No longer directly used for chat orchestration

# --- Define LangChain Tools ---

@tool
async def get_stock_state_tool(symbol: str, timeframe: str = "1day") -> Dict[str, Any]:
    """
    Fetches the comprehensive stock state (technical, fundamental, news) for a given symbol and timeframe.
    Use this tool to gather all necessary information about a stock before performing an AI analysis or answering detailed questions about its current state.
    """
    logger.info(f"LangChain Tool: Calling get_stock_state_for_analysis for {symbol} ({timeframe})")
    try:
        stock_state = await get_stock_state_for_analysis(symbol, timeframe)
        return stock_state.model_dump() # Convert Pydantic model to dict
    except Exception as e:
        logger.error(f"Error in get_stock_state_tool for {symbol}: {e}")
        return {"error": str(e)}

@tool
async def perform_ai_analysis_tool(symbol: str, timeframe: str = "1day") -> Optional[Dict[str, Any]]:
    """
    Performs a comprehensive AI analysis of a stock based on its symbol and timeframe.
    This tool leverages the AI agent to provide an overall bias, technical summary,
    fundamental summary, and risk factors. Use this when the user explicitly asks for an "analysis" or "opinion" on a stock.
    """
    logger.info(f"LangChain Tool: Calling analyze_stock_with_gemini for {symbol} ({timeframe})")
    try:
        analysis = await analyze_stock_with_gemini(symbol, timeframe)
        return analysis
    except Exception as e:
        logger.error(f"Error in perform_ai_analysis_tool for {symbol}: {e}")
        return {"error": str(e)}

@tool # <--- NEW TOOL
async def search_stock_symbol_tool(company_or_symbol: str) -> Optional[str]: # Changed return type
    """
    Searches for stock symbols based on a keyword (company name or partial symbol).
    Use this tool when the user mentions a company name and you need to find its stock symbol.
    Returns the most relevant stock symbol found, or None if no clear symbol is identified.
    """
    logger.info(f"LangChain Tool: Searching for stock symbol with keyword: {company_or_symbol}")
    try:
        results = await search_stock_service(company_or_symbol) # <--- ADDED AWAIT
        if results and results.get("data"):
            # Assuming the first result is the most relevant
            first_result = results["data"][0]
            symbol = first_result.get("symbol")
            if symbol:
                logger.info(f"Found symbol {symbol} for keyword {company_or_symbol}")
                return symbol
        logger.info(f"No clear symbol found for keyword {company_or_symbol}")
        return None # No clear symbol found
    except Exception as e:
        logger.error(f"Error in search_stock_symbol_tool for keyword {company_or_symbol}: {e}")
        return None # Return None on error

# List of all tools available to the agent
tools = [get_stock_state_tool, perform_ai_analysis_tool, search_stock_symbol_tool] # <--- UPDATED TOOLS LIST

# --- LangChain Model and Agent Setup ---

# Initialize the ChatGoogleGenerativeAI model
# Ensure GEMINI_API_KEY is set in your environment
llm = ChatGoogleGenerativeAI(model="gemini-2.5-flash", temperature=0.2, google_api_key=GEMINI_API_KEY) # Changed model to gemini-3-flash-preview

# Define the prompt template for the agent
prompt = (
    "You are a helpful AI assistant specializing in stock market analysis. "
    "You can fetch stock data, search for stock symbols, and perform AI analysis. "
    "Always try to use the available tools to answer questions about specific stocks. "
    "If a user asks for an analysis, use the 'perform_ai_analysis_tool'. "
    "If a user asks for detailed information about a stock's state (technical, fundamental, news), use 'get_stock_state_tool'. "
    "If the user mentions a company name and you need to find its stock symbol, use the 'search_stock_symbol_tool'. "
    "Whenever you mention a specific stock, write its ticker as a Markdown link to its chart page, "
    "for example [AAPL](/stock/AAPL), so the user can open it directly. "
    "Do not give financial advice. State that you are an AI analyst and cannot provide buy/sell recommendations."
)

# Create the agent
agent = create_agent(llm, tools, system_prompt=prompt, checkpointer=InMemorySaver()) # Removed extra comma


def _extract_text(content: Any) -> str:
    """
    Converts a LangChain message content into plain text.
    Gemini models can return a list of content blocks, e.g.
    [{"type": "text", "text": "...", "extras": {"signature": "..."}}], instead of a string.
    Only the text blocks are kept; other blocks (signatures, reasoning, etc.) are ignored.
    """
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        content = [content]
    if isinstance(content, list):
        parts: List[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") == "text":
                text = block.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return "".join(parts)
    return str(content)


# Limit for the conversation history a client may send to restore context.
MAX_HISTORY_MESSAGES = 20


def _history_to_messages(history: Optional[List[Any]]) -> List[Any]:
    """
    Converts client-provided chat history into LangChain messages.
    Only the last MAX_HISTORY_MESSAGES are used, and leading AI messages are dropped
    because the conversation sent to Gemini has to start with a user turn.
    """
    messages: List[Any] = []
    for item in (history or [])[-MAX_HISTORY_MESSAGES:]:
        sender = getattr(item, "sender", None)
        text = getattr(item, "text", "")
        if not text:
            continue
        if sender == "user":
            messages.append(HumanMessage(content=text))
        elif sender == "ai" and messages:
            messages.append(AIMessage(content=text))
    return messages


async def handle_chat_message(
    user_message: str,
    session_id: str = "default_session",
    history: Optional[List[Any]] = None,
) -> str:
    """
    Handles a user's chat message using a LangChain agent with Gemini,
    including function calling and conversation memory.

    Memory lives in process memory (InMemorySaver) and is lost when the Cloud Run instance
    restarts. If the thread has no memory yet but the client sent its history, that history
    is used to restore the context.
    """
    if not GEMINI_API_KEY:
        raise HTTPException(status_code=500, detail="Gemini API key is not configured.")

    try:
        config = {"configurable": {"thread_id": session_id}}
        messages: List[Any] = [HumanMessage(content=user_message)]

        if history:
            state = await agent.aget_state(config)
            if not (state.values or {}).get("messages"):
                messages = _history_to_messages(history) + messages

        response = await agent.ainvoke({"messages": messages}, config)

        ai_response_message = response["messages"][-1]
        return _extract_text(getattr(ai_response_message, "content", ai_response_message))

    except Exception as e:
        logger.error(f"Error in LangChain agent chat session: {e}")
        return "I'm sorry, I encountered an error trying to respond."
