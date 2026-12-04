"""标准物质领域服务：证书按编号聚合多版本，支持补证与补录更正版本。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService, format_scope, parse_scope
from app.store import store


def cert_version(row: dict[str, Any]) -> int:
    """证书版本号容错读取：登记时可能填字符串或留空。"""
    try:
        return int(str(row.get("证书版本") or "").strip())
    except (TypeError, ValueError):
        return 0


class ReferenceService(BaseModuleService):
    MODULE = "reference"
    ENTITY = "标准物质"
    OPERATION_TERM = "物质确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["物质名称", "证书编号", "定值日期", "不确定度", "负责人", "附注", "证书版本", "覆盖范围"]
    REQUIRED_FIELDS = ["物质名称", "证书编号", "定值日期"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"物质确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def after_create(self, entry):
        # 新登记的证书默认第 1 版；同名证书的后续版本走「补录更正」。
        entry["证书版本"] = cert_version(entry) or 1
        entry["覆盖范围"] = format_scope(parse_scope(entry.get("覆盖范围")))

    def _run_action(self, entry_id: int, action: str, remark: str | None = None):
        if action == "补证":
            return self._supplement_scope(entry_id, remark)
        if action == "补录更正":
            return self._register_correction(entry_id, remark)
        return super()._run_action(entry_id, action, remark)

    def _supplement_scope(self, entry_id: int, remark: str | None):
        """核验退回后，在证书的相应版本上补充覆盖范围。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        added = parse_scope(remark)
        if not added:
            return None, "补证需要在备注中给出补充的覆盖范围"
        current = parse_scope(entry.get("覆盖范围"))
        new_items = [item for item in added if item not in current]
        if not new_items:
            return None, f"证书{entry.get('证书编号')}第{cert_version(entry)}版已覆盖：{format_scope(added)}"
        entry["覆盖范围"] = format_scope(current + new_items)
        return entry, (
            f"证书{entry.get('证书编号')}第{cert_version(entry)}版已补证：{format_scope(new_items)}"
        )

    def _register_correction(self, entry_id: int, remark: str | None):
        """补录同名证书的更正版本：版本号 +1，覆盖范围取备注、缺省继承当前版本。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        cert_no = str(entry.get("证书编号") or "").strip()
        if not cert_no:
            return None, "缺少证书编号，无法补录更正版本"
        rows = store.rows(self.MODULE)
        version = max(
            (cert_version(row) for row in rows if str(row.get("证书编号") or "").strip() == cert_no),
            default=0,
        ) + 1
        scope = parse_scope(remark) or parse_scope(entry.get("覆盖范围"))
        new_row = {"id": max((int(row.get("id", 0)) for row in rows), default=0) + 1}
        new_row.update({field: entry.get(field) for field in self.LIST_FIELDS})
        new_row["证书版本"] = version
        new_row["覆盖范围"] = format_scope(scope)
        new_row["status"] = self.STATUS_ORDER[0]
        new_row["pending"] = True
        new_row["abnormal"] = False
        rows.append(new_row)
        return new_row, f"证书{cert_no}已补录更正版本：第{version}版"
