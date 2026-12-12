export const enemyTargets = [
  {value: 5, label: '第一排左'},
  {value: 4, label: '第一排中'},
  {value: 3, label: '第一排右'},
  {value: 2, label: '第二排左'},
  {value: 1, label: '第二排中'},
  {value: 0, label: '第二排右'},
  {value: 8, label: '奥尔加玛丽本体'},
  {value: 6, label: '奥尔加玛丽角L'},
  {value: 7, label: '奥尔加玛丽角R'},
] as const;

export function enemyTargetLabel(value: unknown): string {
  if (value == null) return '';
  return enemyTargets.find(target => target.value === value)?.label
    ?? `未支持的敌方目标（${String(value)}）`;
}
