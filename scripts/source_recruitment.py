"""招聘/点评平台适配器：BOSS直聘、猎聘、拉勾、智联、51job、脉脉、看准网、职友集、OfferShow。

为什么不在这九个平台里写任何抓取代码（包括"partial"的看准网/职友集）：
  全部存在登录墙 + 签名校验（zp_stoken / a_token / 接口签名）+ 滑块风控，
  注册表 direct_fetch 均非严格 true。写抓取代码只会拿到反爬页冒充数据，
  违反反编造硬规则；它们的风险信号检索已由 search_engine 的 site: 站内限定式代跑，
  深链与 manual_steps 交第③层。以后注册表把某平台改成 true，才需要在这里补 fetch()。
"""
from __future__ import annotations

from typing import Any, Dict, List

from models import SOURCE_RECRUITMENT, SOURCE_REVIEW

from source_base import SourceAdapter


class _BlockedRecruitmentAdapter(SourceAdapter):
    """招聘类平台的默认形态：capable() 恒为 False，走基类的 blocked 分支。"""

    source_type = SOURCE_RECRUITMENT
    category = "recruitment"

    def fetch(self, company: str, dimensions: List[str], city: str, industry: str,
              limit: int) -> Dict[str, Any]:
        raise NotImplementedError  # 故意不可达：见模块 docstring


class BossZhipinAdapter(_BlockedRecruitmentAdapter):
    platform = "boss_zhipin"


class LiepinAdapter(_BlockedRecruitmentAdapter):
    platform = "liepin"


class LagouAdapter(_BlockedRecruitmentAdapter):
    platform = "lagou"


class ZhilianAdapter(_BlockedRecruitmentAdapter):
    platform = "zhilian"


class Job51Adapter(_BlockedRecruitmentAdapter):
    platform = "job51"


class MaimaiAdapter(_BlockedRecruitmentAdapter):
    platform = "maimai"


class KanzhunAdapter(_BlockedRecruitmentAdapter):
    platform = "kanzhun"
    source_type = SOURCE_REVIEW
    category = "review"


class JobuiAdapter(_BlockedRecruitmentAdapter):
    platform = "jobui"
    source_type = SOURCE_REVIEW
    category = "review"


class OfferShowAdapter(_BlockedRecruitmentAdapter):
    platform = "offershow"
    source_type = SOURCE_REVIEW
    category = "review"


ADAPTER_CLASSES = [
    BossZhipinAdapter, LiepinAdapter, LagouAdapter, ZhilianAdapter, Job51Adapter,
    MaimaiAdapter, KanzhunAdapter, JobuiAdapter, OfferShowAdapter,
]


def build_adapters(platforms: Any = None, config: Any = None) -> List[SourceAdapter]:
    """实例化推迟到运行期：模块导入不触发注册表读取，保证导入期零副作用。"""
    return [cls(platforms=platforms, config=config) for cls in ADAPTER_CLASSES]
