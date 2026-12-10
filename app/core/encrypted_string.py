"""SQLAlchemy string type that encrypts values before database storage."""
from sqlalchemy import String
from sqlalchemy.types import TypeDecorator

from app.core.encryption import decrypt_field, encrypt_field


class EncryptedString(TypeDecorator):
    impl = String
    cache_ok = True

    def __init__(self, length: int):
        super().__init__(length=length)

    def process_bind_param(self, value, dialect):
        del dialect
        return encrypt_field(value)

    def process_result_value(self, value, dialect):
        del dialect
        return decrypt_field(value)
