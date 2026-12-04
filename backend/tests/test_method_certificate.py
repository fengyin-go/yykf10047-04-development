# 方法引用凭证：证书覆盖范围核验、版本快照、启用留痕与幂等。
import uuid

from app.services import SERVICES
from app.store import store

METHOD = SERVICES["method"]
REFERENCE = SERVICES["reference"]


def _tag() -> str:
    return uuid.uuid4().hex[:6].upper()


def _make_cert(scope: str) -> tuple[str, dict]:
    """登记一份标准物质证书（第 1 版），返回证书编号与记录。"""
    cert_no = f"Z7-{_tag()}"
    entry, missing = REFERENCE.create_entry({
        "物质名称": "标准物质X",
        "证书编号": cert_no,
        "定值日期": "2026-01-05",
        "不确定度": "0.02",
        "负责人": "管理员",
        "附注": "",
        "覆盖范围": scope,
    })
    assert not missing
    return cert_no, entry


def _make_method(scope: str, cert_no: str) -> dict:
    """登记一个检测方法：声明适用范围并引用证书。"""
    entry, missing = METHOD.create_entry({
        "方法编号": f"M18-{_tag()}",
        "方法来源": "国标",
        "适用范围": scope,
        "检出限值": "0.01",
        "负责人": "负责人",
        "附注": "",
        "引用证书": cert_no,
    })
    assert not missing
    return entry


def _credentials(method_id: int) -> list[dict]:
    return [row for row in store.rows("credential") if row.get("方法id") == method_id]


class TestCertificateCoverage:
    def test_shortfall_lists_missing_and_stays_disabled(self):
        """M18 声明甲乙、Z7 只覆盖甲：核验退回列出缺乙，启用被拒且方法保持未启用。"""
        cert_no, _ = _make_cert("甲")
        method = _make_method("甲、乙", cert_no)

        verified, message = METHOD.run_action(method["id"], "范围核验")
        assert verified["核验状态"] == "退回"
        assert verified["核验缺项"] == "乙"
        assert "乙" in message
        assert _credentials(method["id"]) == []

        enabled, message = METHOD.run_action(method["id"], "方法确认")
        assert enabled is None
        assert "乙" in message
        current = METHOD.get_entry(method["id"])
        assert current["status"] != "已确认"
        assert current["核验状态"] == "退回"

    def test_supplement_then_enable_and_correction_keeps_snapshot(self):
        """退回后回到相应版本补证即可核验启用；之后补录更正版本，回查仍是当时核验的覆盖范围。"""
        cert_no, cert = _make_cert("甲")
        method = _make_method("甲、乙", cert_no)

        returned, _ = METHOD.run_action(method["id"], "范围核验")
        assert returned["核验状态"] == "退回"

        # 退回时回到标准物质的相应版本（第 1 版）补证，补上缺项乙。
        supplemented, message = REFERENCE.run_action(cert["id"], "补证", remark="乙")
        assert supplemented is not None
        assert supplemented["覆盖范围"] == "甲、乙"
        assert supplemented["证书版本"] == 1

        verified, message = METHOD.run_action(method["id"], "范围核验")
        assert verified["核验状态"] == "通过"
        assert verified["引用凭证号"]

        enabled, message = METHOD.run_action(method["id"], "方法确认")
        assert enabled is not None
        assert enabled["status"] == "已确认"
        assert enabled["证书版本"] == 1
        assert enabled["核定范围"] == "甲、乙"

        # 另一位管理员补录同名证书的更正版本（范围收窄）。
        corrected, _ = REFERENCE.run_action(cert["id"], "补录更正", remark="甲")
        assert corrected is not None
        assert corrected["证书版本"] == 2

        # 已启用方法回查：仍是当时核验的第 1 版与覆盖范围甲乙。
        current = METHOD.get_entry(method["id"])
        assert current["证书版本"] == 1
        assert current["核定范围"] == "甲、乙"
        assert current["引用凭证号"] == enabled["引用凭证号"]

    def test_enable_uses_credential_snapshot_not_latest_version(self):
        """领取凭证后改正证书再启用：按凭证签发时的第 1 版范围核定，不能套第 2 版范围。"""
        cert_no, cert = _make_cert("甲、乙")
        method = _make_method("甲、乙", cert_no)

        verified, _ = METHOD.run_action(method["id"], "范围核验")
        assert verified["核验状态"] == "通过"
        cred_no = verified["引用凭证号"]

        # 领凭证后补录更正版本：第 2 版只剩甲。
        corrected, _ = REFERENCE.run_action(cert["id"], "补录更正", remark="甲")
        assert corrected["证书版本"] == 2

        enabled, message = METHOD.run_action(method["id"], "方法确认")
        assert enabled is not None
        # 启用留痕：版本 1 的号，配的是版本 1 当时核验的范围甲乙，而非版本 2 的甲。
        assert enabled["证书版本"] == 1
        assert enabled["核定范围"] == "甲、乙"
        assert enabled["引用凭证号"] == cred_no
        assert _credentials(method["id"])[0]["状态"] == "已使用"

    def test_duplicate_verification_reuses_same_credential(self):
        """重复提交相同核验请求只记一张可启用凭证；丢掉回包再请求仍用同一张办理。"""
        cert_no, _ = _make_cert("甲、乙")
        method = _make_method("甲、乙", cert_no)

        first, _ = METHOD.run_action(method["id"], "范围核验")
        assert first["核验状态"] == "通过"
        # 丢掉核验回包，再次提交同样的核验请求。
        second, message = METHOD.run_action(method["id"], "范围核验")
        assert second["核验状态"] == "通过"
        assert second["引用凭证号"] == first["引用凭证号"]
        assert "沿用" in message

        credentials = _credentials(method["id"])
        assert len(credentials) == 1
        assert credentials[0]["状态"] == "可启用"

        enabled, _ = METHOD.run_action(method["id"], "方法确认")
        assert enabled is not None
        assert enabled["引用凭证号"] == first["引用凭证号"]
        assert len(_credentials(method["id"])) == 1

    def test_enable_without_verification_is_rejected(self):
        """未核验直接启用：没有可启用凭证，必须退回先核验。"""
        cert_no, _ = _make_cert("甲、乙")
        method = _make_method("甲、乙", cert_no)

        enabled, message = METHOD.run_action(method["id"], "方法确认")
        assert enabled is None
        assert "范围核验" in message
        assert METHOD.get_entry(method["id"])["status"] != "已确认"
