"""trip_agent.kb — 四层知识库：curated / fact / insight / pricing。

SQLite 单文件存储：
- facts 表（curated 与 fact 共存，PRIMARY KEY(dest, category, key)，INSERT OR REPLACE 幂等）
- insights 表 + insights_fts FTS5 虚表（中文按字符切分：写入前 `"".join(c + " " for c in text)`）
- pricing 表（无主键，同 (dest, kind, key) 先删后插，固定 ttl_days=3）
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

LAYER_CURATED = "curated"
LAYER_FACT = "fact"
LAYER_INSIGHT = "insight"
LAYER_PRICING = "pricing"

PRICING_TTL_DAYS = 3
IMPORT_DEST = "北京"
_IMPORT_DIRS = (("pois", "poi"), ("parking", "parking"), ("restaurants", "restaurant"))
_PAYLOAD_FIELDS = ("name", "ticket", "hours", "booking")

_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS facts(
        dest TEXT NOT NULL,
        category TEXT NOT NULL,
        key TEXT NOT NULL,
        payload TEXT NOT NULL,
        layer TEXT NOT NULL,
        verified_at TEXT NOT NULL,
        ttl_days INTEGER,
        PRIMARY KEY(dest, category, key)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS insights(
        id INTEGER PRIMARY KEY,
        dest TEXT NOT NULL,
        text TEXT NOT NULL,
        source TEXT,
        tags TEXT,
        created_at TEXT NOT NULL
    )
    """,
    "CREATE VIRTUAL TABLE IF NOT EXISTS insights_fts USING fts5(fts_text)",
    """
    CREATE TABLE IF NOT EXISTS pricing(
        dest TEXT NOT NULL,
        kind TEXT NOT NULL,
        key TEXT NOT NULL,
        payload TEXT NOT NULL,
        captured_at TEXT NOT NULL
    )
    """,
)


@dataclass
class Fact:
    payload: dict
    layer: str
    verified_at: str
    ttl_days: int | None


def _tokenize(text: str) -> str:
    """中文简易分词：每字符后补空格，FTS5 unicode61 即可逐字切分（brief 指定，不上 jieba）。"""
    return "".join(c + " " for c in text)


def _verified_at_of(record: dict) -> str:
    """取档案 verified 字段值为 verified_at。

    纯字符串原样返回；「分项→日期」对象取最早日期（整体核验新鲜度以最旧分项为准，
    比 JSON 整串更符合该列的日期语义）；缺失则退回今天。
    """
    verified = record.get("verified")
    if isinstance(verified, str) and verified:
        return verified
    if isinstance(verified, dict):
        dates = sorted(v for v in verified.values() if isinstance(v, str) and v)
        if dates:
            return dates[0]
    return date.today().isoformat()


class KB:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path))
        self.expired_keys: set[str] = set()
        for ddl in _SCHEMA:
            self.conn.execute(ddl)
        self.conn.commit()

    @staticmethod
    def _age_days(verified_at: str, today: date) -> int:
        try:
            verified = date.fromisoformat(str(verified_at)[:10])
        except (TypeError, ValueError):
            return 10**9  # 无法解析视为严重过期，促使采集层重查
        return (today - verified).days

    def put_fact(self, dest: str, category: str, key: str, payload: dict,
                 layer: str, verified_at: str, ttl_days: int | None) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO facts(dest, category, key, payload, layer, verified_at, ttl_days)"
            " VALUES(?,?,?,?,?,?,?)",
            (dest, category, key, json.dumps(payload, ensure_ascii=False),
             layer, verified_at, ttl_days),
        )
        self.conn.commit()

    def list_keys(self, dest: str, category: str, layer: str | None = None) -> list[str]:
        """列出 facts 表匹配 dest/category（可选限定 layer）的去重 key 列表。"""
        if layer is None:
            rows = self.conn.execute(
                "SELECT DISTINCT key FROM facts WHERE dest=? AND category=?",
                (dest, category),
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT DISTINCT key FROM facts WHERE dest=? AND category=? AND layer=?",
                (dest, category, layer),
            ).fetchall()
        return [r[0] for r in rows]

    def list_facts(self, dest: str | None = None, category: str | None = None,
                   layer: str | None = None, limit: int = 500) -> list[dict]:
        """列出 facts 表记录（管理面板用）：可选 dest/category/layer 筛选，
        payload JSON 解析为 dict，按 verified_at DESC 排序。"""
        sql = ("SELECT dest, category, key, payload, layer, verified_at, ttl_days"
               " FROM facts")
        conds: list[str] = []
        params: list[object] = []
        if dest is not None:
            conds.append("dest=?")
            params.append(dest)
        if category is not None:
            conds.append("category=?")
            params.append(category)
        if layer is not None:
            conds.append("layer=?")
            params.append(layer)
        if conds:
            sql += " WHERE " + " AND ".join(conds)
        sql += " ORDER BY verified_at DESC LIMIT ?"
        params.append(limit)
        rows = self.conn.execute(sql, params).fetchall()
        return [
            {"dest": d, "category": c, "key": k, "payload": json.loads(p),
             "layer": lay, "verified_at": va, "ttl_days": ttl}
            for d, c, k, p, lay, va, ttl in rows
        ]

    def delete_fact(self, dest: str, category: str, key: str) -> bool:
        """删除单条 fact（管理面板用）：真删，命中返回 True，不存在返回 False。"""
        cur = self.conn.execute(
            "DELETE FROM facts WHERE dest=? AND category=? AND key=?",
            (dest, category, key),
        )
        self.conn.commit()
        return cur.rowcount > 0

    def get_facts(self, dest: str, category: str, keys: list[str]) -> dict[str, Fact]:
        self.expired_keys = set()
        out: dict[str, Fact] = {}
        today = date.today()
        for key in keys:
            row = self.conn.execute(
                "SELECT payload, layer, verified_at, ttl_days FROM facts"
                " WHERE dest=? AND category=? AND key=?",
                (dest, category, key),
            ).fetchone()
            if row is None:
                continue
            payload, layer, verified_at, ttl_days = row
            if ttl_days is not None and self._age_days(verified_at, today) > ttl_days:
                self.expired_keys.add(key)
                continue
            out[key] = Fact(payload=json.loads(payload), layer=layer,
                            verified_at=verified_at, ttl_days=ttl_days)
        return out

    def put_insight(self, dest: str, text: str, source: str, tags: list[str]) -> None:
        """写入偏好规则；同一 (dest, text) 已存在则**不新增**（保留既有行，不覆盖 source/tags）。

        去重口径：dest 与 text 精确相等（大小写敏感、不额外 strip 前后空白——
        两条写入通道（对话抽取 / 面板录入）都已在调用前 strip，故此处保持原样
        比较即可，避免对存储文本做隐式改写）。仅在真正新增时才写 FTS 行，
        保证 insights 表与 insights_fts 虚表行数一致（无孤儿 FTS 行）。
        """
        if self.conn.execute(
            "SELECT 1 FROM insights WHERE dest=? AND text=? LIMIT 1", (dest, text)
        ).fetchone():
            return
        cur = self.conn.execute(
            "INSERT INTO insights(dest, text, source, tags, created_at) VALUES(?,?,?,?,?)",
            (dest, text, source, json.dumps(tags, ensure_ascii=False),
             datetime.now().isoformat(timespec="seconds")),
        )
        self.conn.execute(
            "INSERT INTO insights_fts(rowid, fts_text) VALUES(?,?)",
            (cur.lastrowid, _tokenize(text)),
        )
        self.conn.commit()

    def search_insights(self, dest: str, query: str, limit: int) -> list[dict]:
        tokens = [t.replace('"', "") for t in _tokenize(query).split()]
        tokens = [t for t in tokens if t]
        if not tokens:
            return []
        match_expr = " AND ".join(f'"{t}"' for t in tokens)
        rows = self.conn.execute(
            "SELECT i.id, i.dest, i.text, i.source, i.tags, i.created_at"
            " FROM insights_fts JOIN insights i ON i.id = insights_fts.rowid"
            " WHERE insights_fts MATCH ? AND i.dest = ?"
            " ORDER BY rank LIMIT ?",
            (match_expr, dest, limit),
        ).fetchall()
        return [
            {"id": rid, "dest": d, "text": t, "source": s,
             "tags": json.loads(tg) if tg else [], "created_at": ca}
            for rid, d, t, s, tg, ca in rows
        ]

    def list_insights(self, dest: str | None = None,
                      limit: int = 500) -> list[dict]:
        """列出 insights 表记录（管理面板用）：可选 dest 筛选，按 id DESC 排序。"""
        if dest is None:
            rows = self.conn.execute(
                "SELECT id, dest, text, source, tags, created_at"
                " FROM insights ORDER BY id DESC LIMIT ?", (limit,),
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT id, dest, text, source, tags, created_at"
                " FROM insights WHERE dest=? ORDER BY id DESC LIMIT ?",
                (dest, limit),
            ).fetchall()
        return [
            {"id": rid, "dest": d, "text": t, "source": s,
             "tags": json.loads(tg) if tg else [], "created_at": ca}
            for rid, d, t, s, tg, ca in rows
        ]

    def rules_for(self, dest: str | None) -> list[dict]:
        """偏好规则注入用：全局规则在前 + 目的地规则，按 id 去重，上限 50 条。

        不使用 FTS——偏好规则是少量全量注入，需关键词反而漏召回（brief 指定）。
        dest 为 None/空 → 只返回全局规则。元素形状同 list_insights。
        """
        global_rules = self.list_insights(dest="全局", limit=50)
        if not dest:
            return global_rules[:50]
        merged: list[dict] = []
        seen: set[int] = set()
        for rule in global_rules + self.list_insights(dest=dest, limit=50):
            if rule["id"] in seen:
                continue
            seen.add(rule["id"])
            merged.append(rule)
        return merged[:50]

    def delete_insight(self, insight_id: int) -> bool:
        """删除单条 insight（管理面板用）：连同 FTS 索引行一并清理，
        命中返回 True，不存在返回 False。"""
        cur = self.conn.execute("DELETE FROM insights WHERE id=?", (insight_id,))
        self.conn.execute("DELETE FROM insights_fts WHERE rowid=?", (insight_id,))
        self.conn.commit()
        return cur.rowcount > 0

    def put_pricing(self, dest: str, kind: str, key: str,
                    payload: dict, captured_at: str) -> None:
        self.conn.execute("DELETE FROM pricing WHERE dest=? AND kind=? AND key=?",
                          (dest, kind, key))
        self.conn.execute(
            "INSERT INTO pricing(dest, kind, key, payload, captured_at) VALUES(?,?,?,?,?)",
            (dest, kind, key, json.dumps(payload, ensure_ascii=False), captured_at),
        )
        self.conn.commit()

    def get_pricing(self, dest: str, kind: str, key: str) -> Fact | None:
        row = self.conn.execute(
            "SELECT payload, captured_at FROM pricing"
            " WHERE dest=? AND kind=? AND key=?"
            " ORDER BY rowid DESC LIMIT 1",
            (dest, kind, key),
        ).fetchone()
        if row is None:
            return None
        payload, captured_at = row
        if self._age_days(captured_at, date.today()) > PRICING_TTL_DAYS:
            return None
        return Fact(payload=json.loads(payload), layer=LAYER_PRICING,
                    verified_at=captured_at, ttl_days=PRICING_TTL_DAYS)


def import_tour_operator(source: Path, db_path: Path) -> int:
    """导入 tour-operator knowledge 资产到精选层（dest 统一「北京」，幂等）。"""
    source = Path(source)
    kb = KB(Path(db_path))
    imported = 0
    for subdir, category in _IMPORT_DIRS:
        folder = source / subdir
        if not folder.is_dir():
            continue
        for path in sorted(folder.glob("*.json")):
            record = json.loads(path.read_text(encoding="utf-8"))
            key = record.get("id") or path.stem
            payload = {f: record[f] for f in _PAYLOAD_FIELDS if f in record}
            kb.put_fact(dest=IMPORT_DEST, category=category, key=key,
                        payload=payload, layer=LAYER_CURATED,
                        verified_at=_verified_at_of(record), ttl_days=None)
            imported += 1
    return imported


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="trip_agent.kb", description="旅行规划知识库（四层 + FTS5）")
    sub = parser.add_subparsers(dest="command", required=True)
    p_import = sub.add_parser(
        "import-tour-operator", help="导入 tour-operator knowledge 精选层资产")
    p_import.add_argument("--source", required=True, type=Path,
                          help="tour-operator knowledge 目录路径")
    p_import.add_argument("--db", required=True, type=Path, help="SQLite 数据库路径")
    args = parser.parse_args(argv)
    if args.command == "import-tour-operator":
        count = import_tour_operator(args.source, args.db)
        print(f"imported {count} records into {args.db}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
