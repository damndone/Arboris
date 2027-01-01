"""What already exists for a requirement that is not met, and how a notice says so.

The delivery check decides whether a requirement is met; this module never changes that. It keeps the notice in
agreement with the receipts: a product that exists but does not qualify is described, not called missing.
``DIAGNOSTIC_CONTENT`` names what each playbook's diagnostics must hold on the primary model, in English and Chinese.
"""
from __future__ import annotations

from .bounds import listed

REPORT_COVERAGE_STEP = ('Compose a report using the exact selected primary, diagnostics, sensitivity and AR references. An earlier '
                        'report cannot cover evidence produced after it; do not relabel or reuse it as complete.')

DIAGNOSTIC_CONTENT = {
    'ols': ("a Breusch-Pagan test and Cook's distance", 'Breusch-Pagan 检验和 Cook 距离'),
    'lmm': ('complete linear mixed-model analysis evidence', '完整的线性混合模型分析证据'),
    'survival': ('a global proportional-hazards test', '比例风险整体检验'),
    'panel': ('a complete within-unit residual summary', '完整的组内残差汇总'),
    'did': ('a complete within-unit residual summary and a pre-trend test on at least one pre-period lead',
            '完整的组内残差汇总，以及至少含一个前导项的预趋势检验'),
    'iv': ('first-stage strength, a certified Anderson-Rubin set, an endogeneity test and, when over-identified, '
           'an over-identification test', '第一阶段强度、已认证的 Anderson-Rubin 集合、内生性检验，过度识别时还需过度识别检验'),
    'time_series': ("ADF, KPSS, Ljung-Box and ARCH tests of the model's own series and innovations",
                    '对模型所用序列和创新项的 ADF、KPSS、Ljung-Box 和 ARCH 检验'),
    'garch': ('ADF, KPSS, Ljung-Box and ARCH tests of the model\'s own series and standardized innovations',
              '对模型所用序列和标准化创新项的 ADF、KPSS、Ljung-Box 和 ARCH 检验'),
    'outcome_family': ('fit checks that all hold', '全部通过的拟合检查')}

_ROLES = {'source': ('the dataset', '数据集'), 'models': ('the main model', '主模型'),
          'diagnostics': ('the selected diagnostics', '选定的诊断'), 'sensitivity': ('the comparison fits', '对照拟合'),
          'results': ('the other selected results', '其他选定结果')}


def composed(products, ref, artifact):
    """A report assembled from selected results, unlike the page every fit or exploration writes for itself."""
    return any((item := products.load({'run_id': ref['run_id'], 'artifact_id': key})) is not None
               and item.artifact_type == 'report_collection' for key in artifact.inputs)


def report_lacks(contract, evidence, refs):
    """The roles of the selected results a report does not cite."""
    absent = {(ref['run_id'], ref['artifact_id']) for ref in refs}
    groups = {'source': [contract['source']], **{role: evidence.get(role) or [] for role in _ROLES if role != 'source'}}
    counts = {role: (sum((ref['run_id'], ref['artifact_id']) in absent for ref in selected), len(selected))
              for role, selected in groups.items()}
    return {'state': 'report_lacks', 'roles': {role: list(count) for role, count in counts.items() if count[0]}}


def closest_report(contract, evidence, reports, uncovered):
    """The composed report that cites the most of the selected results, by what it still lacks."""
    lacking = [refs for ref in reports if (refs := uncovered(ref))]
    return report_lacks(contract, evidence, min(lacking, key=len)) if lacking else None


def same_estimation(main, fits):
    """Fits that repeat the primary's point estimates, or None when any fit's identity is unknown."""
    own = main.get('point_estimation_fingerprint')
    if fits and own and all(fit.get('point_estimation_fingerprint') == own for fit in fits):
        return {'state': 'same_estimation', 'fits': len(fits)}
    return None


def _role_label(role, count, zh):
    lacking, selected = count
    name = _ROLES[role][zh]
    if lacking == selected:
        return name
    return f'{name}（{selected} 项中的 {lacking} 项）' if zh else f"{lacking} of {name.replace('the', f'the {selected}', 1)}"


def present_label(name, family, found, language):
    """The notice line for a product that exists without meeting its requirement."""
    zh = language == 'zh'
    state = found['state']
    if state == 'report_unjudged':
        return ('报告已生成；要先定下主模型，才能核对它该引用哪些结果。' if zh else
                'A report was composed; it can be checked once the main model is settled.')
    if state == 'report_lacks':
        roles = listed([_role_label(role, count, zh) for role, count in found['roles'].items()], len(_ROLES), separator='、' if zh else ', ')
        return f'报告已生成，但没有引用：{roles}。' if zh else f'A report exists, but it does not cite: {roles}.'
    if state == 'record_incomplete':
        needed = DIAGNOSTIC_CONTENT[family][zh]
        return (f'{name}：主模型诊断已有记录，但不完整；需要：{needed}。' if zh else
                f'{name}: diagnostics of the main model are recorded but incomplete; needed: {needed}.')
    if state == 'same_estimation':
        count = found['fits']
        return (f'{name}：另有 {count} 个拟合，但点估计与主模型相同；还缺一个改变设定的对照。' if zh else
                f"{name}: {count} other {'fit repeats' if count == 1 else 'fits repeat'} the main model's point "
                'estimates; a comparison that changes the specification is missing.')
    if state == 'keeps_flagged':
        return (f'{name}：换样本的对照已运行，但仍含高影响观测；还缺去掉它们的对照。' if zh else
                f'{name}: a comparison on another sample ran but still holds high-influence observations; '
                'one without them is missing.')
    if state == 'not_named':
        return (f'{name}：另一样本上的同设定拟合已运行，但还没有指定为去掉高影响观测的对照。' if zh else
                f'{name}: a fit of the same terms on another sample ran, but it is not named as the comparison '
                'without the high-influence observations.')
    raise ValueError(f'unknown state {state}')
