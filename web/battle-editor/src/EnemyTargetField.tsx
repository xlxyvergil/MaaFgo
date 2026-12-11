import {enemyTargetLabel, enemyTargets} from './enemyTargets';

interface EnemyTargetFieldProps {
  label: string;
  value: unknown;
  onChange: (target: number | undefined) => void;
  defaultLabel?: string;
}

export function EnemyTargetField({label, value, onChange, defaultLabel}: EnemyTargetFieldProps) {
  const supported = enemyTargets.find(target => target.value === value);
  const selected = supported?.value ?? (value == null ? '' : 'unsupported');
  return <label className="field">
    <span>{label}</span>
    <select value={selected} onChange={event => {
      const target = event.currentTarget.value;
      onChange(target === '' ? undefined : Number(target));
    }}>
      {defaultLabel && <option value="">{defaultLabel}</option>}
      {enemyTargets.map(target => <option key={target.value} value={target.value}>{target.label}</option>)}
      {selected === 'unsupported' && <option value="unsupported" disabled>{enemyTargetLabel(value)}</option>}
    </select>
    <small>单排战斗使用「第二排」对应的左、中、右。</small>
  </label>;
}
