#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
QA-01 统一测试入口

单命令跑全套测试：
  python3 tests/scripts/run_all.py

可选参数：
  -v, --verbose     显示详细输出
  --json            以 JSON 格式输出结果
  --skip-regex      跳过正则测试
  --skip-p0         跳过 P0 测试
  --skip-p1         跳过 P1 测试
  --with-golden     启用 golden 对比测试（默认已纳入，保留兼容）
  --skip-golden     跳过 golden 对比测试
  --update-golden   更新 golden 基准文件（隐含启用 golden 套件）

执行方式：
  各套件统一以 `python -m pytest <file> -q` 执行，保证 pytest 收集到的
  全量用例都被执行（而非各文件 main() 的手工清单）；通过 pytest 退出码
  判定套件成败（0=通过，非 0=失败；清单内套件缺失或 pytest 未收集到用例
  一律失败，仅用户显式授权的排除模式可跳过），
  通过/失败数从 pytest 输出解析，解析不到标记"数量未知"。

测试套件（共 39 个）：
1. P0 环境变量优先级测试 (test_p0_env_priority.py)
2. P1 标识符解析测试 (test_p1_ident_parsing.py)
3. QA-03 debug_artifacts 测试 (test_qa03_debug_artifacts.py)
4. QA-04 结构化日志测试 (test_qa04_structured_log.py)
5. QA-05 caption 锚点与正文污染测试 (test_caption_anchor_quality.py)
6. QA-06 PDF-to-Markdown CLI 输出路径测试 (test_pdf_to_markdown_cli.py)
7. 健壮性与一致性修复测试 (test_maintenance_fixes.py)
8. 正则表达式测试 (test_regex_patterns.py)
9. A2/A3 配对与精修回归测试 (test_a2_a3_fixes.py)
10. 统一测试入口假绿防护 (test_run_all.py)
11. 视觉审查回归测试 (test_visual_review_20260907.py)
12. 审查修复回归测试 (test_review_fixes_20260922.py)
13. 结构审查回归测试 (test_structure_review_20260922.py)
14. 剩余审查回归测试 (test_remaining_review_20260923.py)
15. 表格尾注回归测试 (test_table_notes_20260923.py)
16. 验收状态与题注对账测试 (test_extraction_status_inventory.py)
17. 审查缺陷修复回归测试 (test_bugfix_20260928.py)
18. 审查缺陷修复回归测试 (test_bugfix_20260929.py)
19. 中文章节标题识别回归测试 (test_text_extract_headings.py)
20. debug 批次分析器测试 (test_analyze_debug_batch.py)
21. 真实排版布局回归测试 (test_real_layout_regressions_20260929.py)
22. 题注识别修复回归测试 (test_bugfix_20260930.py)
23. table_refine 边界测试 (test_table_refine_boundaries_20260930.py)
24. 零 BUG 功能覆盖抽查 (test_zero_bug_coverage_20260930.py)
25. 复核修复回归测试 (test_bugfix_20261001.py)
26. issue 回归测试 (test_issue_regressions_20261006.py)
27. BUG-154~160 回归测试 (test_bugfix_20261123.py)
28. Markdown 结构修复回归测试 (test_markdown_structure_20261123.py)
29. Golden 基线环境隔离回归测试 (test_golden_env_isolation_20261124.py)
30. 维护工具链回归测试 (test_tools_maintenance_20261124.py)
31. 栏检测标准库迁移回归测试 (test_detect_columns_stdlib_20261124.py)
32. 正文字号与 LaTeX 粗体回归测试 (test_body_font_size_20261124.py)
33. 双栏统一、控制字符清洗与扫描共享回归测试 (test_wp2_3_text_unification_20261125.py)
34. 按页解析缓存回归测试 (test_page_parse_cache_20261126.py)
35. 版式模型双栏判定与文本层同源回归测试 (test_layout_model_column_sync_20261126.py)
36. 双栏通栏图与栏沟裁剪回归测试 (test_two_column_figure_clamp_20261126.py)
37. Holdout 清单下载器校验回归测试 (test_holdout_fetch_20261126.py)
另有 Golden 对比测试 (test_extraction_golden.py)，默认纳入，--skip-golden 排除。
"""

import argparse
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import ClassVar, List, Optional, Set, Tuple

# 项目根目录：tests/scripts/ -> 向上三级
PROJECT_ROOT = Path(__file__).parent.parent.parent
TESTS_SCRIPTS_DIR = Path(__file__).parent  # tests/scripts/ 目录

# 允许跳过 golden 的环境变量（与 conftest.py 同口径；本地定向调试用的显式豁免）
ALLOW_GOLDEN_SKIP_ENV = "PDF_SKILL_ALLOW_GOLDEN_SKIP"

# 逐文件套件调用时声明「golden 由本入口另行整轮执行」（conftest 零收集闸门
# 因此对单套件会话放行；评审#4 第 3 条后单文件零收集默认判失败）
GOLDEN_EXTERNAL_ENV = "PDF_SKILL_GOLDEN_EXTERNAL"


@dataclass
class TestSuiteResult:
    """测试套件结果"""
    name: str
    passed: int = 0
    failed: int = 0
    skipped: bool = False
    counts_unknown: bool = False   # 通过/失败数解析不到时置 True
    exit_code: int = 0
    duration_ms: int = 0
    messages: List[str] = field(default_factory=list)
    __test__: ClassVar[bool] = False  # 避免 pytest 把本数据类当测试类收集

    @property
    def total(self) -> int:
        return self.passed + self.failed

    @property
    def success(self) -> bool:
        """以退出码判定成败：exit 0=通过，非 0=失败"""
        return not self.skipped and self.exit_code == 0

    def counts_str(self) -> str:
        if self.counts_unknown:
            return "数量未知"
        return f"{self.passed}/{self.total}"


def run_command(
    cmd: List[str],
    cwd: Optional[Path] = None,
    extra_env: Optional[dict] = None,
) -> Tuple[int, str, str]:
    """运行命令并返回 (exit_code, stdout, stderr)"""
    env = None
    if extra_env:
        env = dict(os.environ)
        env.update(extra_env)
    result = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        cwd=str(cwd or PROJECT_ROOT),
        env=env,
    )
    return result.returncode, result.stdout, result.stderr


def parse_pytest_output(output: str) -> Optional[Tuple[int, int]]:
    """从 pytest 输出解析 (通过数, 失败数)；解析不到返回 None"""
    m_passed = re.search(r'(\d+)\s+passed', output)
    m_failed = re.search(r'(\d+)\s+failed', output)
    m_errors = re.search(r'(\d+)\s+error', output)

    if not (m_passed or m_failed or m_errors):
        return None

    passed = int(m_passed.group(1)) if m_passed else 0
    failed = (int(m_failed.group(1)) if m_failed else 0) + \
             (int(m_errors.group(1)) if m_errors else 0)
    return passed, failed


def parse_legacy_output(output: str) -> Optional[Tuple[int, int]]:
    """从脚本直接运行的中文输出解析 (通过数, 失败数)；解析不到返回 None"""
    m = re.search(r'(\d+)\s*通过.*?(\d+)\s*失败', output)
    if m:
        return int(m.group(1)), int(m.group(2))
    return parse_pytest_output(output)


def _fill_counts(result: TestSuiteResult, output: str, legacy: bool = False) -> None:
    """填充通过/失败数；解析不到标记"数量未知"（禁止空跑记 1 通过）"""
    parsed = parse_legacy_output(output) if legacy else parse_pytest_output(output)
    if parsed is None:
        result.counts_unknown = True
    else:
        result.passed, result.failed = parsed


def run_pytest_suite(
    name: str,
    script_path: Path,
    pytest_args: Optional[List[str]] = None,
    verbose: bool = False,
    golden_external: bool = True,
) -> TestSuiteResult:
    """以 pytest 运行单个测试套件。

    golden_external=True 时向子进程声明 PDF_SKILL_GOLDEN_EXTERNAL=1
    （conftest 的零收集闸门据此放行单套件会话——golden 由本入口另行
    整轮执行，评审#4 第 3 条）。golden 套件本体调用时传 False。
    """
    result = TestSuiteResult(name=name)

    if not script_path.exists():
        result.exit_code = 1
        result.messages.append(f"脚本不存在: {script_path}")
        return result

    cmd = [sys.executable, "-m", "pytest", str(script_path)]
    cmd.extend(pytest_args if pytest_args is not None else ["-q"])

    extra_env = {GOLDEN_EXTERNAL_ENV: "1"} if golden_external else None

    start_time = time.time()
    exit_code, stdout, stderr = run_command(cmd, extra_env=extra_env)
    result.duration_ms = int((time.time() - start_time) * 1000)
    result.exit_code = exit_code

    output = stdout + stderr

    if exit_code == 5:
        # pytest 未收集到任何用例：清单内套件零收集一律失败，禁止假绿
        result.messages.append("pytest 未收集到用例")
        _fill_counts(result, output)
        if verbose:
            result.messages.append(output)
        return result

    _fill_counts(result, output)

    if verbose:
        result.messages.append(output)
    elif exit_code != 0:
        for line in output.split('\n'):
            if 'FAIL' in line or '失败' in line or 'failed' in line.lower():
                result.messages.append(line.strip())

    return result


def run_script_suite(
    name: str,
    script_path: Path,
    args: Optional[List[str]] = None,
    verbose: bool = False,
) -> TestSuiteResult:
    """直接以 python 运行脚本（仅用于 --update-golden 等 pytest 不支持的入口）"""
    result = TestSuiteResult(name=name)

    if not script_path.exists():
        result.exit_code = 1
        result.messages.append(f"脚本不存在: {script_path}")
        return result

    cmd = [sys.executable, str(script_path)] + list(args or [])

    start_time = time.time()
    exit_code, stdout, stderr = run_command(cmd)
    result.duration_ms = int((time.time() - start_time) * 1000)
    result.exit_code = exit_code

    output = stdout + stderr
    _fill_counts(result, output, legacy=True)

    if verbose:
        result.messages.append(output)

    return result


def main(argv: Optional[List[str]] = None) -> int:
    """主函数"""
    parser = argparse.ArgumentParser(
        description="QA-01 统一测试入口"
    )
    parser.add_argument(
        "-v", "--verbose",
        action="store_true",
        help="显示详细输出"
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="以 JSON 格式输出结果"
    )
    parser.add_argument(
        "--skip-regex",
        action="store_true",
        help="跳过正则测试"
    )
    parser.add_argument(
        "--skip-p0",
        action="store_true",
        help="跳过 P0 测试"
    )
    parser.add_argument(
        "--skip-p1",
        action="store_true",
        help="跳过 P1 测试"
    )
    parser.add_argument(
        "--with-golden",
        action="store_true",
        help="启用 golden 对比测试（默认已纳入，保留兼容）"
    )
    parser.add_argument(
        "--skip-golden",
        action="store_true",
        help="跳过 golden 对比测试（退出码非 0；需 "
             "PDF_SKILL_ALLOW_GOLDEN_SKIP=1 才视为合法跳过）"
    )
    parser.add_argument(
        "--update-golden",
        action="store_true",
        help="更新 golden 基准文件（隐含启用 golden 套件）"
    )

    args = parser.parse_args(argv)

    print("\n" + "#"*70)
    print("# QA-01 统一测试入口 - 单命令跑全套")
    print("#"*70)

    results: List[TestSuiteResult] = []

    test_suites = []

    if not args.skip_p0:
        test_suites.append({
            "name": "P0 环境变量优先级测试",
            "path": TESTS_SCRIPTS_DIR / "test_p0_env_priority.py",
        })

    if not args.skip_p1:
        test_suites.append({
            "name": "P1 标识符解析测试",
            "path": TESTS_SCRIPTS_DIR / "test_p1_ident_parsing.py",
        })

    # QA-03: debug 输出与 index 关联
    test_suites.append({
        "name": "QA-03 debug_artifacts 写入测试",
        "path": TESTS_SCRIPTS_DIR / "test_qa03_debug_artifacts.py",
    })

    # QA-04: 失败分级与结构化日志
    test_suites.append({
        "name": "QA-04 结构化日志 run.log.jsonl 测试",
        "path": TESTS_SCRIPTS_DIR / "test_qa04_structured_log.py",
    })

    test_suites.append({
        "name": "QA-05 caption 锚点与正文污染测试",
        "path": TESTS_SCRIPTS_DIR / "test_caption_anchor_quality.py",
    })

    test_suites.append({
        "name": "QA-06 PDF-to-Markdown CLI 输出路径测试",
        "path": TESTS_SCRIPTS_DIR / "test_pdf_to_markdown_cli.py",
    })

    test_suites.append({
        "name": "健壮性与一致性修复测试",
        "path": TESTS_SCRIPTS_DIR / "test_maintenance_fixes.py",
    })

    if not args.skip_regex:
        test_suites.append({
            "name": "正则表达式测试",
            "path": TESTS_SCRIPTS_DIR / "test_regex_patterns.py",
        })

    # A2/A3 配对与精修回归（一对一、多框、逐页回退、四态落盘）
    test_suites.append({
        "name": "A2/A3 配对与精修回归测试",
        "path": TESTS_SCRIPTS_DIR / "test_a2_a3_fixes.py",
    })

    test_suites.append({
        "name": "统一测试入口假绿防护",
        "path": TESTS_SCRIPTS_DIR / "test_run_all.py",
    })

    # 2026-09-22/23 审查修复回归（BUG-072 补齐：此前清单遗漏 6 个套件，
    # 实际 pytest 收集 254 例、入口只跑 156 例并以 0 退出，形成静默假绿）
    test_suites.append({
        "name": "视觉审查回归测试 (20260907)",
        "path": TESTS_SCRIPTS_DIR / "test_visual_review_20260907.py",
    })
    test_suites.append({
        "name": "审查修复回归测试 (20260922)",
        "path": TESTS_SCRIPTS_DIR / "test_review_fixes_20260922.py",
    })
    test_suites.append({
        "name": "结构审查回归测试 (20260922)",
        "path": TESTS_SCRIPTS_DIR / "test_structure_review_20260922.py",
    })
    test_suites.append({
        "name": "剩余审查回归测试 (20260923)",
        "path": TESTS_SCRIPTS_DIR / "test_remaining_review_20260923.py",
    })
    test_suites.append({
        "name": "表格尾注回归测试 (20260923)",
        "path": TESTS_SCRIPTS_DIR / "test_table_notes_20260923.py",
    })
    test_suites.append({
        "name": "验收状态与题注对账测试",
        "path": TESTS_SCRIPTS_DIR / "test_extraction_status_inventory.py",
    })
    test_suites.append({
        "name": "审查缺陷修复回归 (20260928)",
        "path": TESTS_SCRIPTS_DIR / "test_bugfix_20260928.py",
    })
    test_suites.append({
        "name": "debug 批次分析器测试 (20260928)",
        "path": TESTS_SCRIPTS_DIR / "test_analyze_debug_batch.py",
    })
    # 2026-09-29 并行会话产物：通栏表收窄回归与中文标题降级回归
    test_suites.append({
        "name": "审查缺陷修复回归 (20260929)",
        "path": TESTS_SCRIPTS_DIR / "test_bugfix_20260929.py",
    })
    test_suites.append({
        "name": "中文章节标题识别回归测试",
        "path": TESTS_SCRIPTS_DIR / "test_text_extract_headings.py",
    })
    test_suites.append({
        "name": "Markdown 结构修复回归 (20261123)",
        "path": TESTS_SCRIPTS_DIR / "test_markdown_structure_20261123.py",
    })
    # 2026-09-29 并行会话产物：由 PARADISE / SASSI 真实排版缩减得到的布局回归
    test_suites.append({
        "name": "真实排版布局回归 (20260929)",
        "path": TESTS_SCRIPTS_DIR / "test_real_layout_regressions_20260929.py",
    })

    # 2026-09-30 题注识别五修复回归（上角标假题注/字母编号/罗马守卫/复数区间/数字尾注）
    test_suites.append({
        "name": "题注识别修复回归 (20260930)",
        "path": TESTS_SCRIPTS_DIR / "test_bugfix_20260930.py",
    })
    # 2026-09-30 table_refine 高频函数边界测试（BUG 频次榜首文件的对称反例）
    test_suites.append({
        "name": "table_refine 边界测试 (20260930)",
        "path": TESTS_SCRIPTS_DIR / "test_table_refine_boundaries_20260930.py",
    })
    # 2026-09-30 零 BUG 功能覆盖抽查（特征化测试）
    test_suites.append({
        "name": "零 BUG 功能覆盖抽查 (20260930)",
        "path": TESTS_SCRIPTS_DIR / "test_zero_bug_coverage_20260930.py",
    })

    # 2026-10-01 BUG-130~131 / ADJ-015 / DOC-067 回归（跨块题注合并、
    # 表体文字抑制、逐资产嵌入状态、asset-dir 说明）
    test_suites.append({
        "name": "复核修复回归 (20261001)",
        "path": TESTS_SCRIPTS_DIR / "test_bugfix_20261001.py",
    })

    # 2026-10-06 GitHub issue #4~#9 回归（预检/几何参数下界/输出冲突/
    # 渲染硬失败清理与退出码传播/多行标题序列化）
    test_suites.append({
        "name": "issue 回归测试 (20261006)",
        "path": TESTS_SCRIPTS_DIR / "test_issue_regressions_20261006.py",
    })

    # 2026-11-23 BUG-154~160：源路径覆盖、共用清理、旋转坐标、空正文状态、
    # 强制方向、摘要复用类型、评测单文件键
    test_suites.append({
        "name": "安全与评测回归 (20261123)",
        "path": TESTS_SCRIPTS_DIR / "test_bugfix_20261123.py",
    })

    # 2026-11-24 BUG-166：golden 基准按渲染环境分文件。跨平台渲染的同页同框 PNG
    # 只差个别像素，字节数与 sha256 却不同；本环境基准优先、旧版基准回退且不覆盖
    test_suites.append({
        "name": "Golden 基线环境隔离回归 (20261124)",
        "path": TESTS_SCRIPTS_DIR / "test_golden_env_isolation_20261124.py",
    })

    # 2026-11-24 维护工具：动态功能域、探测页数与缓存键、JSON 跨平台 LF
    test_suites.append({
        "name": "维护工具链回归 (20261124)",
        "path": TESTS_SCRIPTS_DIR / "test_tools_maintenance_20261124.py",
    })

    # 2026-11-24 WP-2.1：无 NumPy 双栏、样本不足与直方图末桶右端点
    test_suites.append({
        "name": "栏检测标准库迁移回归 (20261124)",
        "path": TESTS_SCRIPTS_DIR / "test_detect_columns_stdlib_20261124.py",
    })

    # 2026-11-24 WP-2.2：字符加权并簇众数的正文字号只用于标题层级、
    # 版式模型典型字号不变、行内粗体覆盖 LaTeX 粗体字族而结构判定仍只认标志位
    test_suites.append({
        "name": "正文字号与 LaTeX 粗体回归 (20261124)",
        "path": TESTS_SCRIPTS_DIR / "test_body_font_size_20261124.py",
    })

    # 2026-11-25 WP-2.3：统一双栏几何判定（BUG-170）、C0 控制字符清洗（BUG-167）、
    # 渲染元数据字段补齐与单次运行共享扫描
    test_suites.append({
        "name": "双栏统一、控制字符清洗与扫描共享回归 (20261125)",
        "path": TESTS_SCRIPTS_DIR / "test_wp2_3_text_unification_20261125.py",
    })

    # 2026-11-26 WP-2.3 可选项：按页解析缓存（get_text 的 dict/text 与 get_drawings
    # 跨同一文件的多次打开共享），以及页面/文件变更后的失效与变异检测
    test_suites.append({
        "name": "按页解析缓存回归 (20261126)",
        "path": TESTS_SCRIPTS_DIR / "test_page_parse_cache_20261126.py",
    })

    # 2026-11-26 V0.6.15 阶段 1.2：版式模型判出双栏须文本层确认（并排表格页
    # 不再让通栏图被夹到半页），以及栏间留白不计横跨两栏的行
    test_suites.append({
        "name": "版式模型栏位同源回归 (20261126)",
        "path": TESTS_SCRIPTS_DIR / "test_layout_model_column_sync_20261126.py",
    })

    # 2026-11-26 V0.6.15 阶段 2.2：Holdout 双栏论文发现的栏位裁剪缺陷（通栏题注不再
    # 被夹成半幅，栏沟取本页实际正文行，单栏图不伸进邻栏文字）
    test_suites.append({
        "name": "双栏通栏图与栏沟裁剪回归 (20261126)",
        "path": TESTS_SCRIPTS_DIR / "test_two_column_figure_clamp_20261126.py",
    })

    # 2026-11-26 CHK-098：Holdout 下载先校验 sha256 再落盘，坏包不残留；清单的
    # 文档号与文件名不得带路径
    test_suites.append({
        "name": "Holdout 下载器校验回归 (20261126)",
        "path": TESTS_SCRIPTS_DIR / "test_holdout_fetch_20261126.py",
    })

    # 2026-12-01 CHK-101 复审：旋转页公式截图、解析缓存、晚出现双栏
    test_suites.append({
        "name": "V0.6.15 业务复审修复回归 (20261201)",
        "path": TESTS_SCRIPTS_DIR / "test_review_fixes_20261201.py",
    })

    # 2026-12-01 CHK-103：按 CHK-101 清单继续修复的缺陷
    test_suites.append({
        "name": "CHK-103 复审修复回归 (20261201)",
        "path": TESTS_SCRIPTS_DIR / "test_chk103_fixes_20261201.py",
    })

    # 2026-12-01 CHK-104：复审检出的 P1/P2 假修与回归
    test_suites.append({
        "name": "CHK-104 复审 P1/P2 回归 (20261201)",
        "path": TESTS_SCRIPTS_DIR / "test_review_p1_p2_20261201.py",
    })

    test_suites.extend([
        {
            "name": "摘要纯文本归属与旧索引兼容回归 (20261201)",
            "path": TESTS_SCRIPTS_DIR / "test_summary_text_identity_20261201.py",
        },
        {
            "name": "旧索引续表评测回归 (20261201)",
            "path": TESTS_SCRIPTS_DIR / "test_eval_legacy_occurrence_20261201.py",
        },
        {
            "name": "题注对账正文引用回归 (20261201)",
            "path": TESTS_SCRIPTS_DIR / "test_caption_inventory_inline_reference_20261201.py",
        },
        {
            "name": "资产发布故障与摘要复用回归 (20261202)",
            "path": TESTS_SCRIPTS_DIR / "test_asset_publication_20261202.py",
        },
        {
            "name": "参考 PDF 混排与紧凑表回归 (20261202)",
            "path": TESTS_SCRIPTS_DIR / "test_ref_fixes_20261202.py",
        },
        {
            "name": "DocLayout 章节标题与算法结构回归 (20261202)",
            "path": TESTS_SCRIPTS_DIR / "test_doclayout_structure_residual_20261202.py",
        },
        {
            "name": "DocLayout 图表裁剪边界回归 (20261202)",
            "path": TESTS_SCRIPTS_DIR / "test_doclayout_crops_residual_20261202.py",
        },
        {
            "name": "内嵌示例题注对账回归 (20261202)",
            "path": TESTS_SCRIPTS_DIR / "test_caption_example_residual_20261202.py",
        },
    ])

    # 清单完备性闸门：清单是硬编码的，新增 test_*.py 若忘了登记，
    # 就会重演「静默跳过、退出码仍为 0」的假绿。golden 单独处理，故排除。
    explicitly_skipped: Set[str] = set()
    if args.skip_p0:
        explicitly_skipped.add("test_p0_env_priority.py")
    if args.skip_p1:
        explicitly_skipped.add("test_p1_ident_parsing.py")
    if args.skip_regex:
        explicitly_skipped.add("test_regex_patterns.py")
    unregistered = find_unregistered_suites(test_suites, ignored_files=explicitly_skipped)
    if unregistered:
        print("\n" + "!" * 70)
        print("测试清单不完备，以下 test_*.py 未登记到 run_all 清单：")
        for path in unregistered:
            print(f"  - {path.name}")
        print("请在 main() 的 test_suites 中补登记（golden 由 --with/--update-golden 单独处理）")
        print("!" * 70)
        return 1

    # 运行所有 pytest 套件
    for suite in test_suites:
        print(f"\n{'='*60}")
        print(f"运行: {suite['name']}")
        print('='*60)

        result = run_pytest_suite(
            name=suite["name"],
            script_path=suite["path"],
            pytest_args=[] if args.verbose else ["-q"],
            verbose=args.verbose,
        )
        results.append(result)
        _print_suite_result(result)

    # Golden 套件：A0-2 起默认纳入；--skip-golden 排除；--update-golden 走脚本直接入口
    golden_included = not args.skip_golden or args.update_golden
    if golden_included:
        print(f"\n{'='*60}")
        print("运行: Golden 对比测试")
        print('='*60)

        golden_path = TESTS_SCRIPTS_DIR / "test_extraction_golden.py"
        if args.update_golden:
            golden_args = ["--update-golden"]
            if args.verbose:
                golden_args.append("-v")
            result = run_script_suite(
                name="Golden 对比测试（更新基准）",
                script_path=golden_path,
                args=golden_args,
                verbose=args.verbose,
            )
        else:
            result = run_pytest_suite(
                name="Golden 对比测试",
                script_path=golden_path,
                pytest_args=(["-m", "golden"] if args.verbose else ["-q", "-m", "golden"]),
                verbose=args.verbose,
                golden_external=False,  # golden 本体必须真实执行，不声明外部放行
            )
        results.append(result)
        _print_suite_result(result)
    else:
        skipped = TestSuiteResult(
            name="Golden 对比测试",
            skipped=True,
            messages=["--skip-golden 指定跳过"],
        )
        results.append(skipped)
        print(f"\n  SKIP: Golden 对比测试 - {skipped.messages[0]}")

    # 汇总结果
    total_passed = sum(r.passed for r in results)
    total_failed = sum(r.failed for r in results)
    total_skipped = sum(1 for r in results if r.skipped)
    total_duration = sum(r.duration_ms for r in results)
    # 套件级成败以退出码判定，而非解析到的用例数
    suite_failures = sum(1 for r in results if not r.success and not r.skipped)

    print("\n" + "="*70)
    print("测试汇总")
    print("="*70)

    for r in results:
        if r.skipped:
            status = "SKIP"
        elif r.success:
            status = "OK"
        else:
            status = "FAIL"
        print(f"  {status}  {r.name}: {r.counts_str()} ({r.duration_ms}ms)")

    print("-"*70)
    print(f"  总计: {total_passed} 通过, {total_failed} 失败, {total_skipped} 跳过")
    print(f"  耗时: {total_duration}ms")
    print("="*70)

    if args.json:
        output = {
            "summary": {
                "passed": total_passed,
                "failed": total_failed,
                "skipped": total_skipped,
                "duration_ms": total_duration,
            },
            "suites": [
                {
                    "name": r.name,
                    "passed": r.passed,
                    "failed": r.failed,
                    "skipped": r.skipped,
                    "counts_unknown": r.counts_unknown,
                    "exit_code": r.exit_code,
                    "duration_ms": r.duration_ms,
                }
                for r in results
            ]
        }
        print(json.dumps(output, ensure_ascii=False, indent=2))

    # A0-2：golden 被 --skip-golden 跳过时，verdict 必须明确且退出码非 0
    #（本地定向调试可设 PDF_SKILL_ALLOW_GOLDEN_SKIP=1 豁免，但仍打印 warning）
    golden_skipped = args.skip_golden and not args.update_golden
    if golden_skipped:
        if os.environ.get(ALLOW_GOLDEN_SKIP_ENV) == "1":
            print(
                f"\nWARNING: golden 套件被 --skip-golden 跳过"
                f"（{ALLOW_GOLDEN_SKIP_ENV}=1 已允许），本次不算全绿"
            )
        else:
            print("\nVERDICT: 部分运行，golden 被跳过，不算全绿")
            print(f"如确需排除，设环境变量 {ALLOW_GOLDEN_SKIP_ENV}=1")
            return 1

    return 0 if suite_failures == 0 else 1


GOLDEN_SUITE_FILE = "test_extraction_golden.py"


def find_unregistered_suites(
    test_suites: List[dict], *, ignored_files: Optional[Set[str]] = None
) -> List[Path]:
    """返回 tests/scripts/ 下未登记进清单的 test_*.py。

    golden 套件由 --with-golden/--update-golden 单独驱动，不在此列。
    存在的意义：让「新增测试文件忘记登记」立刻失败，而不是静默少跑。
    """
    listed = {Path(suite["path"]).name for suite in test_suites}
    listed.add(GOLDEN_SUITE_FILE)
    listed.update(ignored_files or ())
    return sorted(
        path
        for path in TESTS_SCRIPTS_DIR.glob("test_*.py")
        if path.name not in listed
    )


def _print_suite_result(result: TestSuiteResult) -> None:
    """打印单个套件结果"""
    if result.skipped:
        print(f"  SKIP: {result.messages[0] if result.messages else '未知原因'}")
    elif result.success:
        print(f"  OK: {result.counts_str()} 通过 ({result.duration_ms}ms)")
    else:
        print(f"  FAIL: {result.counts_str()} ({result.duration_ms}ms)")
        for msg in result.messages[:5]:
            print(f"      {msg}")


if __name__ == "__main__":
    sys.exit(main())
