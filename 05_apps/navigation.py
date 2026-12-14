"""Pure navigation contract shared by the workspace sidebar and homepage."""

from __future__ import annotations

from dataclasses import dataclass


USDA_PAGE_TITLE = "USDA平衡表"
SOYBEAN_CROP_PAGE_TITLE = "美豆种植生长"
CANADA_CANOLA_PAGE_TITLE = "加拿大菜籽种植与生长"
BRAZIL_SOY_PAGE_TITLE = "巴西大豆种植与生长"
SOYBEAN_WEATHER_PAGE_TITLE = "大豆天气"
RAPESEED_WEATHER_PAGE_TITLE = "菜籽天气"
PALM_OIL_WEATHER_PAGE_TITLE = "棕榈油天气"
SUGAR_WEATHER_PAGE_TITLE = "白糖天气"
INDIA_CROP_WEATHER_PAGE_TITLE = "印度作物天气"
THAILAND_SUGARCANE_WEATHER_PAGE_TITLE = "泰国甘蔗天气"
GUANGXI_WEATHER_PAGE_TITLE = "广西甘蔗天气"
YUNNAN_WEATHER_PAGE_TITLE = "云南甘蔗天气"
IMPORT_PROFIT_ROUTE_ID = "import_profit"
CANOLA_IMPORT_ROUTE_ID = "canola_import_profit"
PALM_IMPORT_ROUTE_ID = "palm_import_profit"
SUGAR_IMPORT_ROUTE_ID = "sugar_import_profit"
INTERNATIONAL_SPREAD_PAGE_TITLE = "国际价差"
RESEARCH_OVERVIEW_PAGE_TITLE = "研究快览 / 最新变化"
FOREIGN_FX_PAGE_TITLE = "外盘汇率"
SUGAR_BASIS_PAGE_TITLE = "白糖基差"
SUGAR_SPREAD_PAGE_TITLE = "白糖价差"
SUGAR_POSITIONS_PAGE_TITLE = "白糖持仓"


@dataclass(frozen=True)
class NavigationItem:
    """One stable workspace destination and its static homepage description."""

    key: str
    label: str
    target: str
    icon: str
    description: str
    external_env: str | None = None
    detail_label: str | None = None
    detail_text: str | None = None


@dataclass(frozen=True)
class NavigationGroup:
    """One research-task group shared by compact and expanded navigation."""

    title: str
    items: tuple[NavigationItem, ...]
    quick_links: tuple["CommodityQuickLink", ...] = ()


@dataclass(frozen=True)
class CommodityQuickLink:
    """A product-aware shortcut to an existing shared research module."""

    key: str
    label: str
    target: str
    commodity: str


NAVIGATION_GROUPS = (
    NavigationGroup(
        "工作台",
        (
            NavigationItem(
                "research_overview",
                RESEARCH_OVERVIEW_PAGE_TITLE,
                RESEARCH_OVERVIEW_PAGE_TITLE,
                "chart",
                "按各模块独立时间身份汇总确定性的最新变化",
            ),
            NavigationItem(
                "home",
                "工作台首页",
                "首页",
                "brand",
                "研究系统首页",
            ),
        ),
    ),
    NavigationGroup(
        "白糖",
        (
            NavigationItem(
                "sugar_research", "白糖研究", "白糖研究", "leaf",
                "今日变化、更新待办、事件日历和巴西基本面",
            ),
            NavigationItem(
                "sugar_spreads", SUGAR_SPREAD_PAGE_TITLE, SUGAR_SPREAD_PAGE_TITLE, "chart",
                "比较纽约原糖月差、伦敦白糖升水与郑糖月差",
            ),
            NavigationItem(
                "sugar_positions", SUGAR_POSITIONS_PAGE_TITLE, SUGAR_POSITIONS_PAGE_TITLE, "chart",
                "跟踪纽约原糖、伦敦白糖分类持仓及郑糖重点席位",
            ),
            NavigationItem(
                "sugar_basis", SUGAR_BASIS_PAGE_TITLE, SUGAR_BASIS_PAGE_TITLE, "quote",
                "比较柳州白糖现货、01/05/09合约基差与三地主力基差",
            ),
            NavigationItem(
                "sugar_import_profit", "白糖进口利润", SUGAR_IMPORT_ROUTE_ID,
                "quote",
                "比较巴西与泰国配额内外历史利润，保存当日人工录价计算",
                detail_label="覆盖", detail_text="巴西 · 泰国",
            ),
            NavigationItem(
                "sugar_weather", SUGAR_WEATHER_PAGE_TITLE, SUGAR_WEATHER_PAGE_TITLE,
                "leaf", "比较白糖主要甘蔗产区天气及历史同期变化",
                detail_label="覆盖", detail_text="印度 · 泰国 · 广西 · 云南",
            ),
        ),
    ),
    NavigationGroup(
        "豆系",
        (
            NavigationItem(
                "soybean_weekly", "美豆周度跟踪", SOYBEAN_CROP_PAGE_TITLE, "leaf",
                "跟踪美国大豆从田间生长到出口执行的周度变化",
                detail_label="包含", detail_text="种植进度 · 生长状况 · 出口销售 · 出口装船",
            ),
            NavigationItem(
                "brazil_soy", BRAZIL_SOY_PAGE_TITLE, BRAZIL_SOY_PAGE_TITLE, "leaf",
                "比较巴西大豆全国和主要州播种、收割及全国生长阶段",
            ),
            NavigationItem(
                "soybean_weather", "大豆天气", SOYBEAN_WEATHER_PAGE_TITLE, "leaf",
                "监测全球主要大豆产区的降雨、温度与土壤墒情",
                detail_label="覆盖", detail_text="美国 · 巴西 · 阿根廷",
            ),
            NavigationItem(
                "import_profit", "大豆进口榨利", IMPORT_PROFIT_ROUTE_ID, "quote",
                "测算进口大豆盘面净榨利及多年历史季节性",
            ),
        ),
        quick_links=(
            CommodityQuickLink("soybean_meal_spread", "豆粕价差", "价差动态看板", "soybean_meal"),
            CommodityQuickLink("soybean_oil_spread", "豆油价差", "价差动态看板", "soybean_oil"),
            CommodityQuickLink("soybean_meal_positions", "豆粕持仓", "外资与重点席位", "soybean_meal"),
            CommodityQuickLink("soybean_oil_positions", "豆油持仓", "外资与重点席位", "soybean_oil"),
            CommodityQuickLink("soybean_meal_basis", "豆粕现货", "基差/一口价", "soybean_meal"),
            CommodityQuickLink("soybean_oil_basis", "豆油现货", "基差/一口价", "soybean_oil"),
            CommodityQuickLink("soybean_oil_international", "豆油国际价差", "国际价差", "soybean_oil"),
        ),
    ),
    NavigationGroup(
        "菜系",
        (
            NavigationItem(
                "canada_canola", "加拿大菜籽周度跟踪", CANADA_CANOLA_PAGE_TITLE, "leaf",
                "跟踪加拿大菜籽生长与出口执行的历史同期变化",
                detail_label="包含", detail_text="种植进度 · 生长状况 · 周度出口",
            ),
            NavigationItem(
                "rapeseed_weather", "菜籽天气", RAPESEED_WEATHER_PAGE_TITLE, "leaf",
                "监测全球主要菜籽产区天气及历史同期变化",
                detail_label="覆盖", detail_text="加拿大 · 澳大利亚 · 欧盟 · 俄罗斯 · 乌克兰",
            ),
            NavigationItem(
                "canola_import_profit", "加拿大菜籽进口榨利", CANOLA_IMPORT_ROUTE_ID, "quote",
                "测算加拿大菜籽盘面净榨利并比较12个船期月的多年变化",
            ),
        ),
        quick_links=(
            CommodityQuickLink("rapeseed_meal_spread", "菜粕价差", "价差动态看板", "rapeseed_meal"),
            CommodityQuickLink("rapeseed_oil_spread", "菜油价差", "价差动态看板", "rapeseed_oil"),
            CommodityQuickLink("rapeseed_positions", "菜籽持仓", "外资与重点席位", "rapeseed"),
            CommodityQuickLink("rapeseed_meal_positions", "菜粕持仓", "外资与重点席位", "rapeseed_meal"),
            CommodityQuickLink("rapeseed_oil_positions", "菜油持仓", "外资与重点席位", "rapeseed_oil"),
            CommodityQuickLink("rapeseed_meal_basis", "菜粕现货", "基差/一口价", "rapeseed_meal"),
            CommodityQuickLink("rapeseed_oil_basis", "菜油现货", "基差/一口价", "rapeseed_oil"),
            CommodityQuickLink("rapeseed_oil_international", "菜油国际价差", "国际价差", "rapeseed_oil"),
        ),
    ),
    NavigationGroup(
        "棕榈油",
        (
            NavigationItem(
                "palm_oil_weather", "棕榈油天气", PALM_OIL_WEATHER_PAGE_TITLE, "leaf",
                "跟踪东南亚主要棕榈油产区天气变化",
                detail_label="覆盖", detail_text="印度尼西亚 · 马来西亚",
            ),
            NavigationItem(
                "palm_import_profit", "棕榈油进口利润", PALM_IMPORT_ROUTE_ID, "quote",
                "测算24度精炼棕榈油进口利润并比较12个船期月的多年变化",
            ),
        ),
        quick_links=(
            CommodityQuickLink("palm_spread", "棕榈油价差", "价差动态看板", "palm_oil"),
            CommodityQuickLink("palm_positions", "棕榈油持仓", "外资与重点席位", "palm_oil"),
            CommodityQuickLink("palm_basis", "棕榈油现货", "基差/一口价", "palm_oil"),
            CommodityQuickLink("palm_international", "棕榈油国际价差", "国际价差", "palm_oil"),
        ),
    ),
    NavigationGroup(
        "跨品种研究",
        (
            NavigationItem(
                "foreign_fx", FOREIGN_FX_PAGE_TITLE, FOREIGN_FX_PAGE_TITLE, "quote",
                "比较主要农产品相关货币的日度汇率与相对美元强弱",
                detail_label="覆盖", detail_text="巴西 · 加拿大 · 澳大利亚 · 东南亚 · 印度 · 中国",
            ),
            NavigationItem(
                "international_spread", INTERNATIONAL_SPREAD_PAGE_TITLE, INTERNATIONAL_SPREAD_PAGE_TITLE,
                "chart", "比较棕榈油、豆油与菜油的国际现货、能源与生柴相对价值",
            ),
            NavigationItem(
                "spreads_dashboard", "价差动态", "价差动态看板", "chart",
                "研究油脂油料与白糖跨期价差、跨品种套利的历史季节性结构",
            ),
            NavigationItem(
                "basis_domestic", "国内现货（基差与一口价）", "基差/一口价", "quote",
                "查看国内油脂油料现货基差、一口价与地区报价",
            ),
            NavigationItem(
                "foreign_seats", "外资与重点席位", "外资与重点席位", "chart",
                "观察白糖、菜籽、豆粕豆油与棕榈油的内外盘持仓倾向",
            ),
        ),
    ),
    NavigationGroup(
        "全球供需",
        (
            NavigationItem(
                "usda_dashboard",
                "USDA供需平衡",
                USDA_PAGE_TITLE,
                "institution",
                "查看全球主要农产品供需平衡、库存与月度修正",
            ),
            NavigationItem(
                "oil_world_dashboard",
                "Oil World供需平衡",
                "",
                "globe",
                "查看油籽油脂季度供需平衡及相邻报告期变化",
                external_env="OIL_WORLD_DASHBOARD_URL",
            ),
        ),
    ),
    NavigationGroup(
        "系统",
        (
            NavigationItem(
                "status",
                "运行监控",
                "运行监控",
                "monitor",
                "查看数据更新结果、任务状态与运行明细",
            ),
        ),
    ),
)


def research_navigation_groups() -> tuple[NavigationGroup, ...]:
    """Return homepage groups from the same registry, excluding only self-linking home."""

    groups: list[NavigationGroup] = []
    for group in NAVIGATION_GROUPS:
        items = tuple(item for item in group.items if item.key != "home")
        if items:
            groups.append(NavigationGroup(group.title, items, group.quick_links))
    return tuple(groups)


def internal_workspace_pages() -> tuple[str, ...]:
    """Return the unique internal route whitelist in navigation order."""

    return tuple(
        item.target
        for group in NAVIGATION_GROUPS
        for item in group.items
        if not item.external_env
    ) + (INDIA_CROP_WEATHER_PAGE_TITLE, THAILAND_SUGARCANE_WEATHER_PAGE_TITLE,
         GUANGXI_WEATHER_PAGE_TITLE, YUNNAN_WEATHER_PAGE_TITLE)
