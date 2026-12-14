"""证据台账：把 Evidence 持久化成可增删查改的本地记录。

用 JSON + 原子写而不是 SQLite：技能包上传不接受 .db 二进制，且证据量级（数百到数千条）
用索引 dict 完全够用。写入走 tmp+os.replace，中途崩溃不会留下半个文件。
"""
from __future__ import annotations

import threading
from typing import Any, Callable, Dict, List, Optional

from models import Evidence, dedup_evidence, evidence_from_dicts
from utils import get_logger, now_iso, read_json_file, runtime_file, write_json_atomic

logger = get_logger("store")

LEDGER_FILE = "evidence_ledger.json"
_LOCK = threading.RLock()


class EvidenceStore:
    """按公司归组的证据台账。"""

    def __init__(self, filename: str = LEDGER_FILE):
        self.path = runtime_file(filename)
        self._payload: Dict[str, Any] = {}
        self.load()

    # -- I/O ---------------------------------------------------------------

    def load(self) -> Dict[str, Any]:
        with _LOCK:
            data = read_json_file(self.path, default=None)
            if not isinstance(data, dict) or "companies" not in data:
                data = {"version": 1, "updated_at": "", "companies": {}}
            self._payload = data
            return self._payload

    def save(self) -> None:
        with _LOCK:
            self._payload["updated_at"] = now_iso()
            write_json_atomic(self.path, self._payload)

    def reload(self) -> "EvidenceStore":
        self.load()
        return self

    # -- 写入 --------------------------------------------------------------

    def add(self, evidence: List[Evidence], company: str = "") -> Dict[str, Any]:
        """追加证据并按 dedup_key 去重。返回新增/更新/重复计数。"""
        with _LOCK:
            self.load()
            companies = self._payload.setdefault("companies", {})
            created = updated = skipped = 0
            for item in evidence or []:
                key = item.match_key or (Evidence(company=company or item.company).match_key)
                bucket = companies.setdefault(key, {"name": item.company or company, "items": []})
                existing = {i.get("dedup_key"): i for i in bucket["items"] if isinstance(i, dict)}
                payload = item.to_dict()
                if item.dedup_key in existing:
                    old = existing[item.dedup_key]
                    if float(payload.get("confidence") or 0) > float(old.get("confidence") or 0):
                        bucket["items"] = [payload if i.get("dedup_key") == item.dedup_key else i
                                           for i in bucket["items"]]
                        updated += 1
                    else:
                        skipped += 1
                        continue
                else:
                    bucket["items"].append(payload)
                    created += 1
                bucket["name"] = bucket.get("name") or (item.company or company)
            self.save()
            return {"created": created, "updated": updated, "duplicates_skipped": skipped,
                    "total_companies": len(companies)}

    def remove(self, company: str = "", evidence_id: str = "") -> int:
        with _LOCK:
            self.load()
            companies = self._payload.get("companies", {})
            if not company:
                count = 0
                for bucket in companies.values():
                    before = len(bucket.get("items", []))
                    bucket["items"] = [i for i in bucket.get("items", []) if i.get("id") != evidence_id]
                    count += before - len(bucket["items"])
                self.save()
                return count
            key = Evidence(company=company).match_key
            bucket = companies.get(key)
            if not bucket:
                return 0
            before = len(bucket.get("items", []))
            bucket["items"] = [i for i in bucket.get("items", []) if i.get("id") != evidence_id]
            self.save()
            return before - len(bucket["items"])

    def clear(self, company: str = "") -> int:
        with _LOCK:
            self.load()
            companies = self._payload.get("companies", {})
            if company:
                key = Evidence(company=company).match_key
                removed = len(companies.pop(key, {}).get("items", []))
            else:
                removed = sum(len(b.get("items", [])) for b in companies.values())
                self._payload["companies"] = {}
            self.save()
            return removed

    # -- 读取 --------------------------------------------------------------

    def get(self, company: str) -> List[Evidence]:
        with _LOCK:
            if not self._payload.get("companies"):
                self.load()
            bucket = self._payload.get("companies", {}).get(Evidence(company=company).match_key, {})
            return dedup_evidence(evidence_from_dicts(bucket.get("items", [])))

    def get_raw(self, company: str) -> Dict[str, Any]:
        with _LOCK:
            if not self._payload.get("companies"):
                self.load()
            return dict(self._payload.get("companies", {}).get(Evidence(company=company).match_key, {}))

    def all_evidence(self) -> List[Evidence]:
        with _LOCK:
            if not self._payload.get("companies"):
                self.load()
            out: List[Evidence] = []
            for bucket in self._payload.get("companies", {}).values():
                out.extend(evidence_from_dicts(bucket.get("items", [])))
            return out

    def companies(self) -> List[Dict[str, Any]]:
        with _LOCK:
            if not self._payload.get("companies"):
                self.load()
            rows = []
            for key, bucket in self._payload.get("companies", {}).items():
                items = bucket.get("items", [])
                negative = [i for i in items if i.get("polarity") == "negative"]
                dates = sorted([i.get("published_at") for i in items if i.get("published_at")])
                rows.append({
                    "match_key": key,
                    "name": bucket.get("name") or key,
                    "evidence_count": len(items),
                    "negative_count": len(negative),
                    "positive_count": len([i for i in items if i.get("polarity") == "positive"]),
                    "earliest": dates[0] if dates else "",
                    "latest": dates[-1] if dates else "",
                })
            rows.sort(key=lambda r: -r["evidence_count"])
            return rows

    def find(self, predicate: Callable[[Evidence], bool], company: str = "") -> List[Evidence]:
        pool = self.get(company) if company else self.all_evidence()
        return [e for e in pool if predicate(e)]

    def stats(self) -> Dict[str, Any]:
        with _LOCK:
            if not self._payload.get("companies"):
                self.load()
            companies = self._payload.get("companies", {})
            total = sum(len(b.get("items", [])) for b in companies.values())
            by_layer: Dict[str, int] = {}
            by_source: Dict[str, int] = {}
            for bucket in companies.values():
                for item in bucket.get("items", []):
                    by_layer[item.get("layer", "user")] = by_layer.get(item.get("layer", "user"), 0) + 1
                    by_source[item.get("source_type", "user_input")] = by_source.get(item.get("source_type", "user_input"), 0) + 1
            return {
                "path": str(self.path),
                "exists": self.path.exists(),
                "companies": len(companies),
                "evidence_total": total,
                "by_layer": by_layer,
                "by_source_type": by_source,
                "updated_at": self._payload.get("updated_at", ""),
            }
