from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from backend.app.database import get_db
from backend.app.models.shared_prompt import SharedPrompt
from backend.app.services.answer_privacy import citation_sources, public_answer

# Public, unauthenticated: anyone holding a share token may read that one prompt.
router = APIRouter(prefix="/shared", tags=["Shared"])


@router.get("/prompts/{token}")
def get_shared_prompt(token: str, db: Session = Depends(get_db)):
    shared = db.query(SharedPrompt).filter(SharedPrompt.token == token, SharedPrompt.revoked.is_(False)).first()
    if not shared:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Shared prompt not found")
    sources = citation_sources(db, [shared.message_id]) if shared.answer else {}
    answer = public_answer(shared.answer, sources.get(shared.message_id, [])) if shared.answer else shared.answer
    return {"content": shared.content, "answer": answer, "created_at": shared.created_at}
