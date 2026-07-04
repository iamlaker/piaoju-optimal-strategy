"""面向管理驾驶舱的数据整形；不承载业务计算。"""

from __future__ import annotations

from datetime import date

import pandas as pd


YUAN_PER_YI = 100_000_000.0
TYPE_LABELS = {
    "silver": "银行承兑汇票",
    "commercial": "商业承兑汇票",
}
SOURCE_LABELS = {
    "direct": "直贴",
    "transfer": "转贴",
}


def maturity_band(observation_date: date, maturity: pd.Series) -> pd.Series:
    """按实际结清月份与观察月之差生成期限带。"""

    crossings = (
        (maturity.dt.year - observation_date.year) * 12
        + maturity.dt.month
        - observation_date.month
    )
    return crossings.map(
        lambda value: (
            "当月"
            if value <= 0
            else f"{int(value)}M"
            if value <= 6
            else "6M以上"
        )
    )


def prepare_asset_snapshot(
    frame: pd.DataFrame,
    observation_date: date,
) -> pd.DataFrame:
    if frame.empty:
        return frame
    output = frame.copy()
    output["adjusted_maturity_date"] = pd.to_datetime(
        output["adjusted_maturity_date"]
    )
    output["来源"] = output["source"].map(SOURCE_LABELS).fillna(output["source"])
    output["票据类型"] = (
        output["bill_type"].map(TYPE_LABELS).fillna(output["bill_type"])
    )
    output["产品"] = output["来源"] + "·" + output["票据类型"]
    output["期限"] = maturity_band(
        observation_date,
        output["adjusted_maturity_date"],
    )
    output["重点领域"] = output["is_key_sector"].map({0: "非重点", 1: "重点"})
    output["科目"] = output["project_code"].astype(int).astype(str)
    output["余额（亿元）"] = output["amount"] / YUAN_PER_YI
    output["利率加权金额"] = output["余额（亿元）"] * output["buy_rate"] * 100
    output["剩余天数加权金额"] = (
        output["余额（亿元）"]
        * (output["adjusted_maturity_date"].dt.date - observation_date).map(
            lambda delta: delta.days
        )
    )
    output["表内RWA（亿元）"] = output["余额（亿元）"] * output["rwa_ratio"]
    return output


def aggregate_asset_view(
    frame: pd.DataFrame,
    primary: str,
    color: str,
) -> pd.DataFrame:
    if frame.empty:
        return frame
    grouped = (
        frame.groupby([primary, color], dropna=False, as_index=False)
        .agg(
            **{
                "余额（亿元）": ("余额（亿元）", "sum"),
                "票据张数": ("bill_count", "sum"),
                "利率加权金额": ("利率加权金额", "sum"),
                "剩余天数加权金额": ("剩余天数加权金额", "sum"),
                "表内RWA（亿元）": ("表内RWA（亿元）", "sum"),
            }
        )
    )
    grouped["平均买入利率（%）"] = (
        grouped["利率加权金额"] / grouped["余额（亿元）"]
    )
    grouped["平均买入利率（bp）"] = grouped["平均买入利率（%）"] * 100
    grouped["平均剩余期限（天）"] = (
        grouped["剩余天数加权金额"] / grouped["余额（亿元）"]
    )
    grouped["观察维度"] = grouped[primary].astype(str)
    grouped["图例"] = grouped[color].astype(str)
    return grouped
