"""Прогноз потребления ресурсов отделений по месяцам.

Модель: log(y) = уровень отделения + сезонный профиль + тренд.
Подробное описание — в FORECAST.md.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

ID, DATE, REGION = "id", "Дата замера", "Регион"
AREA, SETTLEMENT, KIND = "Площадь участка", "Городское или сельское", "Открытые и закрытые"

# ресурс: (колонка объёма, колонка тарифа, сезон по регионам)
RESOURCES = {
    "electricity": ("Кол-во электроэнергии", "Стоимость электроэнергии в регионе", False),
    "heat":        ("Кол-во тепла",          "Стоимость тепла в регионе",          True),
    "gas":         ("Кол-во газа",           "Стоимость газа в регионе",           True),
    "cold_water":  ("Кол-во холодной воды",  "Стоимость холодной воды в регионе",  False),
    "hot_water":   ("Кол-во горячей воды",   "Стоимость горячей воды в регионе",   False),
    "visitors":    ("Кол-во посетителей",    None,                                 False),
}
DEFAULT_CSV = "synt_df.csv"

Z80 = 1.2816        # 80%-интервал
ANOMALY_MAD = 4.0   # порог аномалии в робастных σ
MIN_CELL = 3        # меньше точек на месяц: не отличить выброс от нормы
DEFAULT_SIGMA = 0.12  # шум, если истории мало для оценки
MIN_TARIFF_MONTHS = 6  # при меньшей истории берём последний тариф


def load(path: str = DEFAULT_CSV) -> pd.DataFrame:
    df = pd.read_csv(path, encoding="utf-8-sig", parse_dates=[DATE])
    df[DATE] = df[DATE].dt.to_period("M")
    return df.sort_values([ID, DATE]).reset_index(drop=True)


def _t(p) -> np.ndarray:
    return np.asarray([x.year * 12 + x.month for x in p], dtype=float)


def _period(t: float) -> pd.Period:
    return pd.Period(year=int((t - 1) // 12), month=int((t - 1) % 12) + 1, freq="M")


@dataclass
class ResourceModel:
    resource: str
    season_by_region: bool | None = None
    level_window: int = 12
    trend_damping: float = 0.9
    robust: bool = True

    season: pd.Series = field(default=None, repr=False)
    active: pd.Series = field(default=None, repr=False)
    level: pd.Series = field(default=None, repr=False)
    trend: float = 0.0
    sigma: float = 0.0
    sigma_common: float = 0.0
    t_ref: float = 0.0
    anomalies: pd.DataFrame = field(default=None, repr=False)

    def __post_init__(self):
        if self.season_by_region is None:
            self.season_by_region = RESOURCES[self.resource][2]

    def _group(self, offices) -> np.ndarray:
        if self.season_by_region:
            return self.office_region.reindex(offices).values
        return np.full(len(offices), "all", dtype=object)

    def fit(self, df: pd.DataFrame) -> "ResourceModel":
        col = RESOURCES[self.resource][0]
        self.office_region = df.groupby(ID)[REGION].first()
        self.all_offices = self.office_region.index
        self.t_ref = float(_t(df[DATE]).max())

        d = df[[ID, DATE, col]].copy()
        d["m"], d["t"] = d[DATE].dt.month, _t(d[DATE])
        d["g"] = self._group(d[ID])

        # кто потребляет ресурс и в какие месяцы
        self.users = d.loc[d[col] > 0, ID].unique()
        du = d[d[ID].isin(self.users)]
        self.active = (du[col] > 0).groupby([du["g"], du["m"]]).mean() > 0.5

        p = du[(du[col] > 0)].copy()
        p = p[self.active.reindex(pd.MultiIndex.from_arrays([p["g"], p["m"]])).fillna(False).values]
        p["ly"] = np.log(p[col])
        key = [p["g"], p["m"]]

        # аномалии: робастная оценка по медианам
        lvl = p.groupby(ID)["ly"].transform("median")
        for _ in range(3):
            ssn = (p["ly"] - lvl).groupby(key).transform("median")
            lvl = (p["ly"] - ssn).groupby(p[ID]).transform("median")
        res = p["ly"] - lvl - ssn
        mad = 1.4826 * res.abs().median()
        cell = p.groupby(key)["ly"].transform("size")
        is_anom = (res.abs() > ANOMALY_MAD * mad) & (cell >= MIN_CELL) & self.robust
        self.anomalies = pd.DataFrame({
            ID: p.loc[is_anom, ID], DATE: p.loc[is_anom, DATE], "resource": self.resource,
            "fact": p.loc[is_anom, col], "expected": np.exp(lvl + ssn)[is_anom],
        }).assign(ratio=lambda x: x["fact"] / x["expected"])
        c = p[~is_anom].copy()

        # сезонный профиль по очищенным данным
        key = [c["g"], c["m"]]
        lvl = c.groupby(ID)["ly"].transform("mean")
        for _ in range(5):
            ssn = (c["ly"] - lvl).groupby(key).transform("mean")
            lvl = (c["ly"] - ssn).groupby(c[ID]).transform("mean")
        season = (c["ly"] - lvl).groupby(key).mean()
        self.season = season - season.groupby(level=0).transform("mean")
        c["ds"] = c["ly"] - pd.Series(self.season.reindex(pd.MultiIndex.from_arrays(key)).values, index=c.index)

        # тренд
        x = c["t"] - c.groupby(ID)["t"].transform("mean")
        yv = c["ds"] - c.groupby(ID)["ds"].transform("mean")
        self.trend = float((x * yv).sum() / max((x * x).sum(), 1e-9))
        if df[DATE].nunique() < 18:
            self.trend = 0.0

        # уровень отделения за последнее окно
        last = c[c["t"] > self.t_ref - self.level_window]
        self.level = (last["ds"] - self.trend * (last["t"] - self.t_ref)).groupby(last[ID]).mean()
        self.level_n = last.groupby(ID).size()
        missing = c.loc[~c[ID].isin(self.level.index)]
        if len(missing):
            self.level = pd.concat([self.level, missing.groupby(ID)["ds"].mean()])
            self.level_n = pd.concat([self.level_n, missing.groupby(ID).size()])

        # шум: отделения + общий для региона
        resid = (c["ds"] - c[ID].map(self.level) - self.trend * (c["t"] - self.t_ref))
        resid = resid[c["t"] > self.t_ref - self.level_window]
        n_i = c.loc[resid.index, ID].map(self.level_n)
        dof = float((1 - 1 / n_i).sum())
        self.sigma = float(np.sqrt((resid ** 2).sum() / dof)) if dof > 0 else DEFAULT_SIGMA
        if len(c) < 3 * (c[ID].nunique() + len(self.season)):
            self.sigma = max(self.sigma, DEFAULT_SIGMA)
        rm = pd.DataFrame({"r": resid, "reg": c.loc[resid.index, ID].map(self.office_region),
                           "t": c.loc[resid.index, "t"]})
        g = rm.groupby(["reg", "t"])["r"].agg(["mean", "size"])
        common_var = 0.0
        if len(g) > 1:
            common_var = max(float(g["mean"].var() - (self.sigma ** 2 / g["size"]).mean()), 0.0)
        n_years = max(df[DATE].nunique() / 12, 1.0)
        n_per_group = len(self.users) / (self.office_region.nunique() if self.season_by_region else 1)
        season_var = (common_var + self.sigma ** 2 / n_per_group) / n_years
        year_var = self._year_shift_var(c)
        self.sigma_common = float(np.sqrt(common_var + season_var + year_var))

        # холодный старт: уровень по карточке
        attrs = df.groupby(ID)[[AREA, SETTLEMENT, KIND, REGION]].first().loc[self.level.index]
        attrs = attrs[attrs[AREA] > 0]
        if len(attrs):
            X, y = _attr_matrix(attrs), self.level.reindex(attrs.index).values
            coef, *_ = np.linalg.lstsq(X.values, y, rcond=None)
            self.attr_coef = pd.Series(coef, index=X.columns)
            self.card_var = float(np.var(y - X.values @ coef))
        return self

    def _year_shift_var(self, c: pd.DataFrame) -> float:
        """Погодный сдвиг региона между годами; без двух лет истории — значение по умолчанию."""
        default = 0.04 ** 2 if self.season_by_region else 0.015 ** 2
        y = c[DATE].dt.year
        if y.nunique() < 2:
            return default
        r = c["ds"] - c.groupby(ID)["ds"].transform("mean")
        g = r.groupby([c[ID].map(self.office_region), y]).agg(["mean", "size"])
        d2, noise = [], []
        for reg, gg in g.groupby(level=0):
            gg = gg.droplevel(0).sort_index()
            for y1, y2 in zip(gg.index[:-1], gg.index[1:]):
                d2.append((gg.loc[y2, "mean"] - gg.loc[y1, "mean"]) ** 2)
                noise.append(self.sigma ** 2 * (1 / gg.loc[y1, "size"] + 1 / gg.loc[y2, "size"]))
        if not d2:
            return default
        return max(float(np.mean(d2) - np.mean(noise)), 0.0)

    def level_from_card(self, card: pd.DataFrame) -> pd.Series:
        """Уровень нового отделения по карточке."""
        X = _attr_matrix(card).reindex(columns=self.attr_coef.index, fill_value=0.0)
        self.office_region = pd.concat([self.office_region, card[REGION]])
        self.office_region = self.office_region[~self.office_region.index.duplicated(keep="last")]
        return pd.Series(X.values @ self.attr_coef.values, index=card.index)

    def predict(self, horizon: int, offices: pd.Series | None = None) -> pd.DataFrame:
        if offices is None:
            level, n_lvl = self.level, self.level_n.reindex(self.level.index).values
            non_users = self.all_offices.difference(self.users)
        else:
            level, n_lvl, non_users = offices, self.sigma ** 2 / max(self.card_var, 1e-9), pd.Index([])
        steps = np.arange(1, horizon + 1)
        phi = self.trend_damping
        damp = np.cumsum(phi ** steps) if phi < 1 else steps.astype(float)
        last = _period(self.t_ref)
        grp = self._group(level.index)

        rows = []
        for h, dk in zip(steps, damp):
            p = last + int(h)
            idx = pd.MultiIndex.from_arrays([grp, np.full(len(grp), p.month)])
            active = self.active.reindex(idx)
            off = active.eq(False).values
            # месяца нет в истории: прогноз NaN, а не 0
            season = self.season.reindex(idx).where(active.notna()).values
            mu = level.values + season + self.trend * dk
            s_ind = np.sqrt(self.sigma ** 2 * (1 + 1 / n_lvl) + (0.002 * h) ** 2)
            s = np.sqrt(s_ind ** 2 + self.sigma_common ** 2)
            rows.append(pd.DataFrame({
                ID: level.index, DATE: p, "horizon": h, "resource": self.resource,
                "forecast": np.where(off, 0.0, np.exp(mu + s ** 2 / 2)),
                "lo80": np.where(off, 0.0, np.exp(mu - Z80 * s)),
                "hi80": np.where(off, 0.0, np.exp(mu + Z80 * s)),
                "sigma_log": np.where(off, 0.0, s_ind), "sigma_common": self.sigma_common,
            }))
            if len(non_users):
                rows.append(pd.DataFrame({ID: non_users, DATE: p, "horizon": h, "resource": self.resource,
                                          "forecast": 0.0, "lo80": 0.0, "hi80": 0.0,
                                          "sigma_log": 0.0, "sigma_common": 0.0}))
        return pd.concat(rows, ignore_index=True)

    def explain(self, region: str | None = None) -> dict:
        """Параметры модели для объяснения прогноза."""
        g = region if self.season_by_region else "all"
        s = self.season.loc[g]
        act = self.active.loc[g]
        f = np.exp(s)
        return {
            "resource": self.resource, "group": g,
            "active_months": [int(m) for m, v in act.items() if v],
            "seasonal_multiplier": {int(m): round(float(v), 2) for m, v in f.items()},
            "peak_month": int(f.idxmax()), "low_month": int(f.idxmin()),
            "trend_pct_per_year": round(float(np.expm1(self.trend * 12) * 100), 1),
            "monthly_noise_pct": round(float(np.expm1(self.sigma) * 100), 1),
            "anomalies_in_history": int(len(self.anomalies)),
        }


def _attr_matrix(attrs: pd.DataFrame) -> pd.DataFrame:
    X = pd.DataFrame(index=attrs.index)
    X["const"] = 1.0
    X["log_area"] = np.log(attrs[AREA].astype(float))
    X["rural"] = (attrs[SETTLEMENT] == "село").astype(float)
    X["open"] = (attrs[KIND] == "открытое").astype(float)
    for r in sorted(attrs[REGION].unique()):
        X[f"reg_{r}"] = (attrs[REGION] == r).astype(float)
    return X


def forecast_tariffs(df: pd.DataFrame, horizon: int, resources: list[str] | None = None,
                     by: str = REGION) -> pd.DataFrame:
    """Прогноз тарифов по региону или отделению: линейный тренд по последним 12 месяцам с тарифом."""
    out = []
    last = df[DATE].max()
    t_last = _t([last])[0]
    for res in resources or list(RESOURCES):
        tcol = RESOURCES[res][1]
        if tcol is None:
            continue
        tr = df.groupby([by, DATE])[tcol].first().dropna().reset_index()
        for key, g in tr.groupby(by):
            g = g.tail(12)
            t = _t(g[DATE]) - t_last
            a, b = np.polyfit(t, g[tcol].values, 1) if len(g) >= MIN_TARIFF_MONTHS else (0.0, g[tcol].iloc[-1])
            for h in range(1, horizon + 1):
                out.append({by: key, DATE: last + h, "resource": res, "tariff": max(b + a * h, 0.0)})
    return pd.DataFrame(out, columns=[by, DATE, "resource", "tariff"])


def forecast(df: pd.DataFrame, horizon: int = 12, resources: list[str] | None = None,
             office_ids: list[str] | None = None) -> pd.DataFrame:
    """Прогноз по отделениям на horizon месяцев: объём, 80%-интервал, тариф, стоимость."""
    resources = resources or list(RESOURCES)
    fc = pd.concat([ResourceModel(r).fit(df).predict(horizon) for r in resources], ignore_index=True)
    if office_ids is not None:
        fc = fc[fc[ID].isin(office_ids)]
    fc = fc.merge(df.groupby(ID)[REGION].first(), left_on=ID, right_index=True)
    fc = fc.merge(forecast_tariffs(df, horizon), on=[REGION, DATE, "resource"], how="left")
    fc["cost_rub"] = fc["forecast"] * fc["tariff"]
    return fc


def detect_anomalies(df: pd.DataFrame, resources: list[str] | None = None) -> pd.DataFrame:
    """Аномалии в истории с переплатой в рублях (excess_rub)."""
    out = []
    for r in resources or list(RESOURCES):
        a = ResourceModel(r).fit(df).anomalies
        tcol = RESOURCES[r][1]
        if tcol and len(a):
            t = df[[ID, DATE, tcol]].rename(columns={tcol: "tariff"})
            a = a.merge(t, on=[ID, DATE])
            a["excess_rub"] = (a["fact"] - a["expected"]) * a["tariff"]
        out.append(a)
    return pd.concat(out, ignore_index=True).sort_values("ratio", ascending=False)


def aggregate(fc: pd.DataFrame, by: list[str]) -> pd.DataFrame:
    """Сумма прогнозов по региону или сети с интервалом."""
    f = fc.copy()
    f["_var"] = (np.exp(f["sigma_log"] ** 2) - 1) * f["forecast"] ** 2
    g = f.groupby(by + [DATE, "horizon", "resource"]).agg(
        forecast=("forecast", "sum"), _var=("_var", "sum"), _sc=("sigma_common", "max"))
    sd = np.sqrt(g["_var"] + (g["_sc"] * g["forecast"]) ** 2)
    g = g.drop(columns="_sc")
    g["lo80"], g["hi80"] = (g["forecast"] - Z80 * sd).clip(lower=0), g["forecast"] + Z80 * sd
    return g.drop(columns="_var").reset_index()


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Прогноз потребления отделений")
    ap.add_argument("csv", nargs="?", default=DEFAULT_CSV)
    ap.add_argument("--horizon", type=int, default=12)
    ap.add_argument("--office", action="append")
    ap.add_argument("--out", default="forecast_out.csv")
    a = ap.parse_args()
    res = forecast(load(a.csv), a.horizon, office_ids=a.office)
    res.to_csv(a.out, index=False, encoding="utf-8-sig")
    print(f"Сохранено {len(res)} строк в {a.out}")
