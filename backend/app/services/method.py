"""检测方法领域服务：方法启用前先按引用证书做覆盖范围核验，凭方法引用凭证启用。

核验流程：方法声明「适用范围」并指定「引用证书」→ 范围核验比对证书当前版本
的覆盖范围 → 通过则签发方法引用凭证（绑定证书编号、版本与覆盖范围快照），
结果同步到方法审签台账（核验状态/缺项/凭证号/版本）→ 负责人持凭证办启用。
凭证只按签发时的版本快照核定，证书后续补录更正版本不影响已签发的凭证。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.services.base import BaseModuleService, format_scope, parse_scope
from app.services.reference import cert_version
from app.store import store

CREDENTIAL_MODULE = "credential"


class MethodService(BaseModuleService):
    MODULE = "method"
    ENTITY = "检测方法"
    OPERATION_TERM = "方法确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["方法编号", "方法来源", "适用范围", "检出限值", "负责人", "附注",
                   "引用证书", "核验状态", "核验缺项", "引用凭证号", "证书版本", "核定范围"]
    REQUIRED_FIELDS = ["方法编号", "方法来源", "适用范围"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"方法确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def after_create(self, entry):
        entry["核验状态"] = str(entry.get("核验状态") or "").strip() or "未核验"

    def run_action(self, entry_id: int, action: str, remark: str | None = None):
        # 核验与启用要同步写方法引用凭证台账，放在同一个写事务里。
        with store.edit(self.MODULE, extra=[CREDENTIAL_MODULE]):
            return self._run_action(entry_id, action, remark)

    def _run_action(self, entry_id: int, action: str, remark: str | None = None):
        if action == "范围核验":
            return self._verify_scope(entry_id)
        if action == "方法确认":
            return self._enable_with_credential(entry_id)
        return super()._run_action(entry_id, action, remark)

    # ---- 范围核验：比对声明范围与证书当前版本覆盖范围，签发/复用引用凭证 ----

    def _verify_scope(self, entry_id: int):
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        cert_no = str(entry.get("引用证书") or "").strip()
        if not cert_no:
            return None, "缺少引用证书，无法核验"
        declared = parse_scope(entry.get("适用范围"))
        if not declared:
            return None, "缺少适用范围，无法核验"
        cert = self._latest_cert(cert_no)
        if cert is None:
            return None, f"证书{cert_no}未登记，无法核验"
        version = cert_version(cert) or 1
        covered = parse_scope(cert.get("覆盖范围"))
        missing = [item for item in declared if item not in covered]
        entry["证书版本"] = version
        if missing:
            # 核验退回：缺项写入审签台账，方法保持未启用，回标准物质相应版本补证。
            entry["核验状态"] = "退回"
            entry["核验缺项"] = format_scope(missing)
            entry["引用凭证号"] = ""
            return entry, (
                f"证书{cert_no}第{version}版覆盖不足，缺项：{format_scope(missing)}，"
                f"请回到标准物质相应版本补证，方法保持未启用"
            )
        credential = self._find_active_credential(entry["id"], cert_no, version)
        if credential is None:
            credential = self._issue_credential(entry, cert_no, version, declared, covered)
            message = f"核验通过，签发引用凭证{credential['凭证号']}（证书{cert_no}第{version}版）"
        else:
            # 相同核验请求只记一张可启用凭证；丢掉回包再请求仍拿到同一张。
            message = f"核验通过，沿用已签发的引用凭证{credential['凭证号']}（证书{cert_no}第{version}版）"
        entry["核验状态"] = "通过"
        entry["核验缺项"] = ""
        entry["引用凭证号"] = credential["凭证号"]
        return entry, message

    # ---- 启用：必须持可启用凭证，按凭证签发时的版本快照核定 ----

    def _enable_with_credential(self, entry_id: int):
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if entry.get("status") == "已确认":
            return None, f"{self.ENTITY} {entry_id} 已启用，无需重复办理"
        credential = self._latest_active_credential(entry["id"])
        if credential is None:
            if entry.get("核验状态") == "退回" and entry.get("核验缺项"):
                return None, (
                    f"证书覆盖不足，缺项：{entry['核验缺项']}，方法保持未启用"
                )
            return None, "尚未取得可启用的引用凭证，请先执行范围核验"
        declared = parse_scope(entry.get("适用范围"))
        snapshot = parse_scope(credential.get("覆盖范围"))
        missing = [item for item in declared if item not in snapshot]
        if missing:
            return None, (
                f"引用凭证{credential['凭证号']}覆盖不足，缺项：{format_scope(missing)}，"
                f"方法保持未启用"
            )
        # 按凭证快照（签发时的证书版本与覆盖范围）核定并留痕，供启用后回查。
        entry["status"] = "已确认"
        entry["pending"] = False
        entry["abnormal"] = False
        entry["核验状态"] = "通过"
        entry["核验缺项"] = ""
        entry["引用凭证号"] = credential["凭证号"]
        entry["证书版本"] = credential["证书版本"]
        entry["核定范围"] = credential["覆盖范围"]
        credential["状态"] = "已使用"
        self.after_action(entry, "方法确认")
        return entry, (
            f"{self.ENTITY}已方法确认：引用凭证{credential['凭证号']}，"
            f"证书{credential['证书编号']}第{credential['证书版本']}版，"
            f"核定范围{credential['覆盖范围']}"
        )

    # ---- 证书与凭证台账 ----

    @staticmethod
    def _latest_cert(cert_no: str) -> dict[str, Any] | None:
        """同名证书取当前最新版本（版本号最大，并列取最近登记）。"""
        rows = [
            row for row in store.rows("reference")
            if str(row.get("证书编号") or "").strip() == cert_no
        ]
        if not rows:
            return None
        return max(rows, key=lambda row: (cert_version(row), int(row.get("id", 0))))

    @staticmethod
    def _find_active_credential(method_id: int, cert_no: str, version: int) -> dict[str, Any] | None:
        for row in store.rows(CREDENTIAL_MODULE):
            if (row.get("方法id") == method_id and row.get("证书编号") == cert_no
                    and row.get("证书版本") == version and row.get("状态") == "可启用"):
                return row
        return None

    @staticmethod
    def _latest_active_credential(method_id: int) -> dict[str, Any] | None:
        rows = [
            row for row in store.rows(CREDENTIAL_MODULE)
            if row.get("方法id") == method_id and row.get("状态") == "可启用"
        ]
        if not rows:
            return None
        return max(rows, key=lambda row: int(row.get("id", 0)))

    @staticmethod
    def _issue_credential(entry: dict[str, Any], cert_no: str, version: int,
                          declared: list[str], covered: list[str]) -> dict[str, Any]:
        rows = store.rows(CREDENTIAL_MODULE)
        next_id = max((int(row.get("id", 0)) for row in rows), default=0) + 1
        credential = {
            "id": next_id,
            "凭证号": f"CRED-{next_id:04d}",
            "方法id": entry["id"],
            "方法编号": entry.get("方法编号"),
            "证书编号": cert_no,
            "证书版本": version,
            "声明范围": format_scope(declared),
            "覆盖范围": format_scope(covered),
            "状态": "可启用",
            "核验时间": datetime.now().isoformat(timespec="seconds"),
        }
        rows.append(credential)
        return credential
