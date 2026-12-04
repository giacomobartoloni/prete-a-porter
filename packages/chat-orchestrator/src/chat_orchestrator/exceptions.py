"""Adapter-specific exceptions."""

from typing import Any, Dict, Optional

from chat_core.exceptions import PreteAPorterException, ValidationException


# Database Exceptions
class DatabaseException(PreteAPorterException):
    """Base exception for database-related errors."""
    
    def __init__(
        self,
        message: str,
        user_message_it: Optional[str] = None,
        error_code: Optional[str] = None,
        details: Optional[Dict[str, Any]] = None
    ):
        super().__init__(
            message=message,
            user_message_it=user_message_it or "Errore nel salvataggio dei dati. Riprova più tardi.",
            error_code=error_code or "DB_ERROR",
            details=details
        )


class DatabaseConnectionException(DatabaseException):
    """Raised when database connection fails."""
    
    def __init__(self, message: str = "Database connection failed"):
        super().__init__(
            message=message,
            user_message_it="Impossibile connettersi al database. Riprova più tardi.",
            error_code="DB_CONNECTION_ERROR"
        )


class DatabaseQueryException(DatabaseException):
    """Raised when database query fails."""
    
    def __init__(self, message: str, query: Optional[str] = None):
        super().__init__(
            message=message,
            user_message_it="Errore nel recupero dei dati. Riprova più tardi.",
            error_code="DB_QUERY_ERROR",
            details={"query": query} if query else {}
        )


# WebSocket Exceptions
class WebSocketException(PreteAPorterException):
    """Base exception for WebSocket-related errors."""
    
    def __init__(
        self,
        message: str,
        user_message_it: Optional[str] = None,
        error_code: Optional[str] = None,
        details: Optional[Dict[str, Any]] = None
    ):
        super().__init__(
            message=message,
            user_message_it=user_message_it or "Errore di connessione. Riprova più tardi.",
            error_code=error_code or "WS_ERROR",
            details=details
        )


class WebSocketConnectionException(WebSocketException):
    """Raised when WebSocket connection fails."""
    
    def __init__(self, message: str = "WebSocket connection failed", session_id: Optional[str] = None):
        super().__init__(
            message=message,
            user_message_it="Connessione interrotta. Riconnettiti e riprova.",
            error_code="WS_CONNECTION_ERROR",
            details={"session_id": session_id} if session_id else {}
        )


class WebSocketMessageException(WebSocketException):
    """Raised when WebSocket message handling fails."""
    
    def __init__(
        self,
        message: str,
        session_id: Optional[str] = None,
        message_type: Optional[str] = None
    ):
        super().__init__(
            message=message,
            user_message_it="Errore nella comunicazione. Riprova.",
            error_code="WS_MESSAGE_ERROR",
            details={
                "session_id": session_id,
                "message_type": message_type
            }
        )


class SessionValidationException(ValidationException):
    """Raised when session validation fails."""
    
    def __init__(self, message: str, session_id: Optional[str] = None):
        super().__init__(
            message=message,
            user_message_it="Sessione non valida o scaduta. Ricarica la pagina.",
            error_code="INVALID_SESSION",
            field="session_id"
        )
