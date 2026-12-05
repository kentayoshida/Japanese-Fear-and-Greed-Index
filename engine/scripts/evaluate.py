#!/usr/bin/env python3
"""逆張り有用性の評価レポートを生成する（API キー不要・オフラインで再現可能）。

入力 : web/public/data/history_components.<variant>.csv（run_daily.py が出力）
出力 : docs/evaluation/report.md（人が読む）/ docs/evaluation/metrics.json（機械可読）

主軸は ③ 逆張り：買い持ち前提で、スコア < --long を買い、> --short を利食い売り（保有株の
--trim-frac を売却し、< --long で現金を全額買い戻す）の目安として使えるか。
期間は「調整用（--start〜--holdout-start の前日）」「検証用（--holdout-start〜）」「全期間」。
調整用の将来リターンは検証期間の価格を使わない（検証期間を凍結するため）。

例: cd engine && python scripts/evaluate.py
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ENGINE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = ENGINE_ROOT.parent
sys.path.insert(0, str(ENGINE_ROOT))

from fgi.evaluate import EvalParams, evaluate_variant, load_components  # noqa: E402

DATA_DIR = REPO_ROOT / "web" / "public" / "data"
OUT_DIR = REPO_ROOT / "docs" / "evaluation"

IND_JA = {
    "momentum_125dma": "#1 モメンタム",
    "advance_decline_25": "#2 騰落レシオ",
    "new_high_low": "#3 新高値−新安値",
    "nikkei_vi": "#4 日経VI",
    "option_skew": "#5 オプション・スキュー",
    "margin_pl_ratio": "#6 信用評価損益率",
    "short_selling_ratio": "#7 空売り比率",
    "safe_haven": "#8 セーフヘイブン",
}


def _pct(x, nd=1, sign=True):
    if x is None:
        return "—"
    return f"{x * 100:+.{nd}f}%" if sign else f"{x * 100:.{nd}f}%"


def _pts(x, nd=1):
    """差をパーセントポイントで（例 −12.3pt）。"""
    return "—" if x is None else f"{x * 100:+.{nd}f}pt"


def _sgn(x, nd=2):
    return "—" if x is None else f"{x:+.{nd}f}"


def _px(x):
    return "—" if x is None else f"{x:,.0f}"


def _rate(x):
    return "—" if x is None else f"{x * 100:.0f}%"


def _num(x, nd=2):
    return "—" if x is None else f"{x:.{nd}f}"


def _contrarian_table(per: dict, horizons) -> list[str]:
    c = per["contrarian"]
    lines = ["| ゾーン | 集計 | " + " | ".join(f"{h}日後" for h in horizons) + " |",
             "| --- | --- | " + " | ".join("---" for _ in horizons) + " |"]
    for side, label in (("long", "買い（<閾値）"), ("short", "利食い（>閾値）")):
        ev = c[side]["events"]
        dy = c[side]["days"]
        lines.append(f"| {label} | 突入イベント 件数 / 勝率 / 平均 / t | " + " | ".join(
            (f"{ev[str(h)]['n']} / {_rate(ev[str(h)].get('hit'))} / {_pct(ev[str(h)].get('mean'))}"
             f" / {_num(ev[str(h)].get('t'))}") if ev[str(h)]["n"] else "0"
            for h in horizons) + " |")
        lines.append(f"| {label} | 全該当日 日数 / 勝率 / 平均（超過） | " + " | ".join(
            (f"{dy[str(h)]['n']} / {_rate(dy[str(h)].get('hit'))} / {_pct(dy[str(h)].get('mean'))}"
             f"（{_pct(dy[str(h)].get('excess'))}）") if dy[str(h)]["n"] else "0"
            for h in horizons) + " |")
    nd = c["neutral_days"]
    lines.append("| 中立域 | 全該当日 日数 / 上昇率 / 平均 | " + " | ".join(
        (f"{nd[str(h)]['n']} / {_rate(nd[str(h)].get('hit'))} / {_pct(nd[str(h)].get('mean'))}")
        if nd[str(h)]["n"] else "0" for h in horizons) + " |")
    return lines


def _trim_tables(per: dict, p) -> list[str]:
    """①買い持ち＋利食い と ②買い持ち の比較（総合・年別・サイクル別）。"""
    tb = per.get("trim_vs_bh") or {}
    if not tb.get("strategy"):
        return ["（比較できる日数が不足）", ""]
    s, b, d = tb["strategy"], tb["buy_hold"], tb["diff"]
    out = ["| 項目 | ① 買い持ち＋利食い | ② 買い持ち | 差（①−②） |",
           "| --- | --- | --- | --- |",
           f"| 累積リターン | {_pct(s.get('total'))} | {_pct(b.get('total'))} | {_pts(d.get('total'))} |",
           f"| 年率リターン | {_pct(s.get('cagr'))} | {_pct(b.get('cagr'))} | {_pts(d.get('cagr'))} |",
           f"| シャープレシオ | {_num(s.get('sharpe'))} | {_num(b.get('sharpe'))} | {_sgn(d.get('sharpe'))} |",
           f"| 最大ドローダウン | {_pct(s.get('max_dd'))} | {_pct(b.get('max_dd'))} | {_pts(d.get('max_dd'))} |",
           f"| 年率の値動き幅（標準偏差） | {_pct(s.get('ann_vol'), 1, False)} | {_pct(b.get('ann_vol'), 1, False)} | {_pts(d.get('ann_vol'))} |",
           f"| 平均株式比率 | {_rate(tb.get('avg_equity_share'))} | 100% | — |",
           f"| 取引回数（利食い / 買い戻し） | {tb.get('trims')} / {tb.get('rebuys')} | 0 | — |",
           f"| 期末の現金比率 | {_rate(tb.get('end_cash_share'))} | 0% | — |",
           ""]
    if tb.get("yearly"):
        out += ["年別：", "", "| 年 | ① 利食いあり | ② 買い持ち | 差（①−②） | 利食い / 買い戻し |",
                "| --- | --- | --- | --- | --- |"]
        for y in tb["yearly"]:
            out.append(f"| {y['year']} | {_pct(y['strategy'])} | {_pct(y['buy_hold'])} | "
                       f"{_pts(y['diff'])} | {y['trims']} / {y['rebuys']} |")
        out.append("")
    if tb.get("cycles"):
        out += ["サイクル別（利食いから買い戻しまで。寄与＝期末評価額の差 ①−② への寄与、初期資金比）：", "",
                "| 利食い日 | 売値 | 買い戻し日 | 買値 | 間の指数騰落 | 売却額の比率 | ①−② への寄与 |",
                "| --- | --- | --- | --- | --- | --- | --- |"]
        for cy in tb["cycles"]:
            buy = cy["buy_date"] or f"未（期末 {cy['end_date']}）"
            out.append(f"| {cy['sell_date']} | {_px(cy['sell_px'])} | {buy} | {_px(cy['buy_px'])} | "
                       f"{_pct(cy['index_move'])} | {_rate(cy['sold_value_share'])} | {_pts(cy['contribution'])} |")
        total = sum(cy["contribution"] or 0 for cy in tb["cycles"])
        out += [f"| 合計 | | | | | | {_pts(total)} |", ""]
    return out


def _period_section(name: str, per: dict, p: EvalParams) -> list[str]:
    if not per or per.get("n_days", 0) == 0:
        return [f"### {name}", "", "対象日なし（採用指標数の条件を満たす日がない）。", ""]
    out = [f"### {name}（{per['range'][0]} 〜 {per['range'][1]}・{per['n_days']} 日）", ""]
    out.append(f"スコア < {p.long_th:g} の日の割合 {_rate(per['band_share']['lt25'])}、"
               f"> {p.short_th:g} の日の割合 {_rate(per['band_share']['gt75'])}。")
    out += ["", "**③ 逆張り：シグナル後の指数の値動き**（翌日終値を起点。買いの勝率は上昇した割合、"
            "利食いの勝率は売却後に下落した割合＝高いほど良い売り時）", ""]
    out += _contrarian_table(per, p.horizons)
    out += ["", f"**③ ①買い持ち＋利食い と ②買い持ち の成績比較**（> {p.short_th:g} に入ったら保有株の "
            f"{p.trim_frac:.0%} を売却、< {p.long_th:g} に入ったら現金を全額買い戻し。いずれも翌営業日終値で約定、現金の利息 0）", ""]
    out += _trim_tables(per, p)
    co, st = per["coincident"], per["stability"]
    out += ["", "**補助 ① 同時整合性・② 安定性**", "",
            "| 項目 | 値 |", "| --- | --- |",
            f"| 急落日（−3%以下）に恐怖側（<45）だった割合 | {_rate(co['stress_fear_share'])}（{co['stress_days']} 日） |",
            f"| 急騰日（+3%以上）に強欲側（>55）だった割合 | {_rate(co['rally_greed_share'])}（{co['rally_days']} 日） |",
            f"| 60日高値からの下落率との順位相関 | {_num(co['spearman_dd60'])} |",
            f"| 20日リターンとの順位相関 | {_num(co['spearman_ret20'])} |",
            f"| スコア日次変化の標準偏差 | {_num(st['daily_change_std'])} |",
            f"| ±3%超の日にスコアが相場と逆行した割合 | {_rate(st['opposite_share'])}（{st['big_move_days']} 日） |",
            f"| 張り付き（<5 / >95）の日の割合 | {_rate(per['saturation'].get('low_lt5'))} / {_rate(per['saturation'].get('high_gt95'))} |",
            ""]
    return out


def _indicator_section(per: dict, p: EvalParams) -> list[str]:
    ind = per.get("indicators", {})
    h = per.get("sensitivity", {}).get("horizon", 20)
    out = [f"**指標別診断**（指標単体のスコアで同じ閾値を当てた場合・{h}日後）", "",
           "| 指標 | Long突入 件数/勝率/平均 | Short突入 件数/勝率/平均 | 急落日の恐怖判定 | 20日リターン相関 | 張り付き <5 / >95 | 日次変化σ |",
           "| --- | --- | --- | --- | --- | --- | --- |"]
    for iid, v in ind.items():
        if not v.get("n"):
            out.append(f"| {IND_JA.get(iid, iid)} | データなし | | | | | |")
            continue
        le, se = v["long_events"], v["short_events"]
        out.append(
            f"| {IND_JA.get(iid, iid)} | "
            f"{le['n']} / {_rate(le.get('hit'))} / {_pct(le.get('mean'))} | "
            f"{se['n']} / {_rate(se.get('hit'))} / {_pct(se.get('mean'))} | "
            f"{_rate(v['stress_fear_share'])} | {_num(v['spearman_ret20'])} | "
            f"{_rate(v['saturation'].get('low_lt5'))} / {_rate(v['saturation'].get('high_gt95'))} | "
            f"{_num(v['daily_change_std'])} |")
    cm = per.get("indicator_corr")
    if cm:
        ids = list(cm.keys())
        out += ["", "**指標間の順位相関**（高いほど同じ情報を重複して持つ）", "",
                "| | " + " | ".join(f"#{list(IND_JA).index(i) + 1}" if i in IND_JA else i for i in ids) + " |",
                "| --- | " + " | ".join("---" for _ in ids) + " |"]
        for r in ids:
            out.append(f"| {IND_JA.get(r, r)} | " + " | ".join(_num(cm[r][c]) for c in ids) + " |")
    out.append("")
    return out


def _sensitivity_section(per: dict) -> list[str]:
    sens = per.get("sensitivity")
    if not sens:
        return []
    out = ["**利食いルールの感度（全期間・参考。調整には使わない）**：利食い閾値 × 売却割合（買い戻しは 25 未満）", "",
           "| 利食い閾値 | 売却割合 | 利食い回数 | ① 累積 | 差（①−②）累積 | ① 最大DD | 差（①−②）最大DD |",
           "| --- | --- | --- | --- | --- | --- | --- |"]
    for g in sens["grid"]:
        out.append(f"| {g['trim_th']:g} | {g['trim_frac']:.0%} | {g['trims']} | {_pct(g['total'])} | "
                   f"{_pts(g['diff_total'])} | {_pct(g['max_dd'])} | {_pts(g['diff_max_dd'])} |")
    out.append("")
    return out


def render(results: dict, p: EvalParams, args) -> str:
    lines = ["# 逆張り有用性の評価レポート", "",
             f"生成: {results['generated_at']}　/　入力: `web/public/data/history_components.<版>.csv`", "",
             "## 前提", "",
             f"- **主軸は ③ 逆張り**：買い持ちを前提に、スコア < {p.long_th:g} を買い（押し目）、"
             f"> {p.short_th:g} を利食い売りの目安として使えるか。売りから入ること（空売り）は想定しない。",
             "- 日 t のスコアは翌朝 6:00 JST 公開のため **翌営業日の終値で約定**（将来リターン = close(t+1+h)/close(t+1)−1）。",
             f"- 評価対象は採用指標数 {p.min_coverage} 以上の日のみ。開始 {args.start}。",
             f"- **調整用**は {args.holdout_start} より前（将来リターンも {args.holdout_start} 以降の価格は使わない）、"
             f"**検証用**は {args.holdout_start} 以降。検証用は調整に使わない。",
             f"- 「突入イベント」はゾーンに入った初日（直前 {p.cooldown} 日はゾーン外）。重なりのない標本に近く、t 値の目安に使う。"
             "「全該当日」は重複を含むため件数が水増しされる。",
             "- 既知の限界：#2 騰落の母集団は現在のプライム銘柄（過去日に生存者バイアス）。#6 の過去分は週次信用残の推計（tier-2）が中心。"
             "日経225 版の公式 CSV より前は連動 ETF(1321) で補完。",
             ""]
    for key, r in results["variants"].items():
        cov = r["coverage"]
        lines += [f"## {key} 版", "",
                  f"採用指標数：最大 {cov.get('max')}、最大に達した初日 {cov.get('first_full_date')}。"
                  f"月別の最小値：{', '.join(f'{k}:{v}' for k, v in list(cov.get('min_by_month', {}).items()))}", ""]
        lines += _period_section("調整用", r["calibration"], p)
        lines += _period_section("検証用", r["holdout"], p)
        lines += _period_section("全期間", r["full"], p)
        if r["full"].get("n_days"):
            lines += _indicator_section(r["full"], p)
            lines += _sensitivity_section(r["full"])
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description="逆張り有用性の評価レポート")
    ap.add_argument("--variant", default="all", help="版キー（all で variants.json の全版）")
    ap.add_argument("--data-dir", default=str(DATA_DIR))
    ap.add_argument("--out-dir", default=str(OUT_DIR))
    ap.add_argument("--start", default="2024-01-04")
    ap.add_argument("--holdout-start", default="2026-11-01")
    ap.add_argument("--min-coverage", type=int, default=8)
    ap.add_argument("--long", type=float, default=25.0)
    ap.add_argument("--short", type=float, default=75.0, help="利食い閾値（これを超えたら一部売却）")
    ap.add_argument("--trim-frac", type=float, default=1.0 / 3.0, help="利食いで売る保有株の割合")
    ap.add_argument("--exit", type=float, default=50.0)
    ap.add_argument("--horizons", default="5,20,60,120")
    args = ap.parse_args()

    data_dir = Path(args.data_dir)
    if args.variant == "all":
        manifest = json.loads((data_dir / "variants.json").read_text(encoding="utf-8"))
        keys = [v["key"] for v in manifest["variants"]]
    else:
        keys = [args.variant]

    results = {"generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
               "params": {}, "variants": {}}
    p = None
    for key in keys:
        path = data_dir / f"history_components.{key}.csv"
        if not path.exists():
            print(f"[skip] {path} がありません（run_daily.py 実行後に生成されます）", file=sys.stderr)
            continue
        df = load_components(path)
        p = EvalParams(long_th=args.long, short_th=args.short, exit_level=args.exit,
                       trim_frac=args.trim_frac,
                       horizons=tuple(int(h) for h in args.horizons.split(",")),
                       min_coverage=args.min_coverage)
        results["variants"][key] = evaluate_variant(df, p, args.start, args.holdout_start)
    if p is None:
        print("ERROR: 評価できる版がありません。", file=sys.stderr)
        return 1
    results["params"] = {k: (list(v) if isinstance(v, tuple) else v)
                         for k, v in p.__dict__.items() if k != "indicator_ids"}
    results["params"].update({"start": args.start, "holdout_start": args.holdout_start})

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "metrics.json").write_text(json.dumps(results, ensure_ascii=False, indent=2),
                                          encoding="utf-8")
    (out_dir / "report.md").write_text(render(results, p, args), encoding="utf-8")
    print(f"report : {out_dir / 'report.md'}")
    print(f"metrics: {out_dir / 'metrics.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
