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
    <small>{selected === 6 || selected === 7 || selected === 8
      ? '戴冠战 EX1 地属性按游戏中的角名选择。角 L 在画面右侧，角 R 在画面左侧。'
      : '单排战斗使用「第二排」对应的左、中、右。'}</small>
  </label>;
}
