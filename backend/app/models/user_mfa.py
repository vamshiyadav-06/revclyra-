"""Optional authenticator enrollment, isolated from public user serialization."""
from sqlalchemy import BigInteger, Boolean, Column, DateTime, ForeignKey, JSON, String, Text
from backend.app.database import Base


class UserMfa(Base):
    __tablename__ = "user_mfa"
    user_id = Column(String(36), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    enabled = Column(Boolean, nullable=False, default=False, server_default="false")
    secret_ciphertext = Column(Text, nullable=True)
    pending_ciphertext = Column(Text, nullable=True)
    pending_expires_at = Column(DateTime, nullable=True)
    last_counter = Column(BigInteger, nullable=False, default=-1, server_default="-1")
    recovery_hashes = Column(JSON, nullable=False, default=list, server_default="[]")
