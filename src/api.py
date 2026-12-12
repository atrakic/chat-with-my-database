import sqlite3
from fastapi import Depends, FastAPI
from src.utils import get_db


app = FastAPI()


@app.get("/employees")
def read_employees(conn: sqlite3.Connection = Depends(get_db)):
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM employees")
    rows = cursor.fetchall()
    return [dict(row) for row in rows]
