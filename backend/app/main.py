from collections.abc import Iterator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI
from pydantic import BaseModel
from sqlalchemy import Connection, Engine, text

from app.db import make_engine
from app.freshness import get_data_freshness
from app.schemas import Envelope


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.engine = make_engine()
    yield
    app.state.engine.dispose()


app = FastAPI(title="TokenLedger", version="0.1.0", lifespan=lifespan)


def get_conn() -> Iterator[Connection]:
    engine: Engine = app.state.engine
    with engine.connect() as conn:
        yield conn


class Health(BaseModel):
    status: str
    database: bool


@app.get("/healthz", response_model=Envelope[Health])
def healthz(conn: Connection = Depends(get_conn)) -> Envelope[Health]:
    conn.execute(text("SELECT 1"))
    return Envelope(
        data=Health(status="ok", database=True),
        data_freshness=get_data_freshness(conn),
    )
