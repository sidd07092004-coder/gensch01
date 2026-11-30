from pydantic import BaseModel, Field

class LoginRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=255, examples=["admin@ekdant.edu"])
    password: str = Field(..., min_length=4, max_length=1024)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str
    role: str

class ChangePasswordRequest(BaseModel):
    old_password: str = Field(..., min_length=1, max_length=1024)
    new_password: str = Field(..., min_length=8, max_length=1024)
