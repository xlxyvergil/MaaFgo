export const enemyTargets = [
  {value: 5, label: '第一排左'},
  {value: 4, label: '第一排中'},
  {value: 3, label: '第一排右'},
  {value: 2, label: '第二排左'},
  {value: 1, label: '第二排中'},
  {value: 0, label: '第二排右'},
] as const;

export function enemyTargetLabel(value: unknown): string {
  if (value == null) return '';
  return enemyTargets.find(target => target.value === value)?.label
    ?? `未支持的敌方目标（${String(value)}）`;
}
