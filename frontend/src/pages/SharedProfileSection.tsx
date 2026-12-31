import { useEffect, useState, type FormEvent } from 'react';
import { accountApi, type Account, type SharedChanges, type SharedTextField } from '../api/account';
import { AuthApiError, clearAuthSession, tokenManager } from '../api/auth';

const fields = {
  real_name: ['姓名', 80], organization: ['单位', 160], major: ['专业', 300], research_direction: ['研究方向', 2000],
  department: ['院系／部门', 300], education_stage: ['学历阶段', 500], major_code: ['专业代码', 80], supervisor: ['导师', 2000],
  discipline_field: ['学科领域', 2000], research_interest: ['研究兴趣', 2000], postdoc_station: ['博士后流动站', 2000],
  major_research_direction: ['专业及研究方向（合填）', 2000],
  city: ['所在城市', 80], job_position: ['职位', 300], professional_title_level: ['职称级别', 2000],
  specific_title: ['具体职称', 2000], identity_description: ['身份说明', 2000],
  bio: ['社区简介', 200], personal_introduction: ['个人介绍', 5000],
} satisfies Record<SharedTextField, [string, number]>;
type Key = keyof SharedChanges;
const core: SharedTextField[] = ['real_name', 'organization', 'major', 'research_direction'];
const groups: [string, Key[]][] = [
  ['教育与研究', ['department', 'education_stage', 'major_code', 'supervisor', 'discipline_field',
    'research_interest', 'postdoc_station', 'major_research_direction']],
  ['职业与身份', ['city', 'job_position', 'professional_title_level', 'specific_title', 'identities', 'identity_description']],
  ['个人介绍', ['bio', 'personal_introduction']],
];
const identities = ['科研工作者', '高校教师', '学生', '企业从业者', '本科生', '硕士研究生', '博士研究生', '在站博士后', '在职人员', '其他'];
const label = (key: Key) => key === 'identities' ? '身份' : fields[key][0];
const display = (value: string[] | string | null | undefined) =>
  (Array.isArray(value) ? value.join('、') : value) || '未填写';
const equal = (a: string | string[] | null | undefined, b: string | string[] | null | undefined) => JSON.stringify(a ?? '') === JSON.stringify(b ?? '');

type Props = {
  account: Account; token: string; editing: boolean; disabled: boolean;
  onOpen: () => void; onClose: () => void; onSaved: () => void;
  onUpdate: (account: Account) => void; onDirty: (dirty: boolean) => void;
};

export default function SharedProfileSection(props: Props) {
  const { account, token, editing, disabled, onOpen, onClose, onSaved, onUpdate, onDirty } = props;
  const base = account.shared_profile;
  const [draft, setDraft] = useState<SharedChanges>({});
  const [custom, setCustom] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [conflicts, setConflicts] = useState<Key[]>([]);
  const selected = draft.identities ?? base.identities;
  const options = [...new Set([...identities, ...base.identities, ...selected])];
  const changes: SharedChanges = {};
  for (const key of Object.keys(draft) as Key[]) {
    if (key === 'identities') {
      if (!equal(selected, base.identities)) changes.identities = selected;
    } else {
      const value = draft[key]!.trim();
      if (value !== (base[key] ?? '').trim()) changes[key] = value;
    }
  }
  const keys = Object.keys(changes) as Key[];
  const dirty = !!keys.length || !!custom.trim();
  useEffect(() => {
    if (!dirty) return;
    onDirty(true);
    const warn = (e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = true; };
    window.addEventListener('beforeunload', warn);
    return () => { onDirty(false); window.removeEventListener('beforeunload', warn); };
  }, [dirty, onDirty]);

  function reset() {
    setDraft({});
    setConflicts([]);
    setCustom('');
    setError('');
  }
  function addIdentity() {
    const value = custom.trim();
    if (!value || selected.length >= 10) return;
    if (!selected.includes(value)) setDraft({ ...draft, identities: [...selected, value] });
    setCustom('');
  }
  function resolve(key: Key, useLatest: boolean) {
    if (useLatest) {
      const next = { ...draft };
      delete next[key];
      setDraft(next);
    }
    setConflicts(conflicts.filter(field => field !== key));
  }

  async function save(event: FormEvent) {
    event.preventDefault();
    if (busy || conflicts.length || !keys.length || custom.trim()) return;
    const blank = core.find(key => changes[key] === '');
    if (blank) return setError(label(blank) + '已填写，不能清空。');
    setBusy(true);
    setError('');
    try {
      let result: Account;
      try {
        result = await accountApi.editShared(token, account.version, changes);
      } catch (e) {
        if (!(e instanceof AuthApiError && e.status === 409)) throw e;
        // Keep only edited fields. Never replay a write against a new version automatically.
        const latest = await accountApi.load(token);
        if (tokenManager.get() !== token) return;
        const fresh = latest.shared_profile;
        if (keys.every(key => equal(changes[key], fresh[key]))) {
          onUpdate(latest);
          reset();
          onSaved();
          return;
        }
        const overlap = keys.filter(key => !equal(base[key], fresh[key]) && !equal(changes[key], fresh[key]));
        setDraft(changes);
        setConflicts(overlap);
        onUpdate(latest);
        setError('资料已在其他页面更新，已保留本次修改。请核对后再保存。');
        return;
      }
      if (tokenManager.get() !== token) return;
      onUpdate(result);
      reset();
      onSaved();
    } catch (e) {
      if (tokenManager.get() !== token) return;
      if (e instanceof AuthApiError && e.status === 401) clearAuthSession();
      else setError(e instanceof Error ? e.message : '保存失败，请重试');
    } finally { setBusy(false); }
  }

  function field(key: Key) {
    if (!editing) return <div key={key} className="shared-value">
      <dt>{label(key)}</dt><dd>{display(base[key])}</dd>
    </div>;
    if (key === 'identities') return <fieldset key={key} className="shared-identities">
      <legend>身份</legend>
      <p>由本人填写，可多选，最多 10 项。</p>
      <div className="shared-options">
        {options.map(value => <button type="button" key={value} aria-pressed={selected.includes(value)}
          disabled={selected.length >= 10 && !selected.includes(value)}
          onClick={() => setDraft({ ...draft, identities: selected.includes(value)
            ? selected.filter(v => v !== value) : [...selected, value] })}>{value}</button>)}
      </div>
      <div className="account-code">
        <input aria-label="自定义身份" placeholder="自定义身份" maxLength={80} value={custom}
          onChange={e => setCustom(e.target.value)}
          onKeyDown={e => {
            if (e.key === 'Enter' && !e.nativeEvent.isComposing) { e.preventDefault(); addIdentity(); }
          }} />
        <button type="button" disabled={!custom.trim() || selected.length >= 10} onClick={addIdentity}>添加</button>
      </div>
    </fieldset>;
    const [title, maxLength] = fields[key];
    const control = {
      id: 'shared-' + key, maxLength, name: key, value: draft[key] ?? base[key] ?? '',
      onChange: (e: FormEvent<HTMLInputElement | HTMLTextAreaElement>) => setDraft({ ...draft, [key]: e.currentTarget.value }),
    };
    const multiline = maxLength > 500 || key === 'bio';
    const wide = key === 'major' || (multiline && !['supervisor', 'specific_title', 'professional_title_level'].includes(key));
    return <div key={key} className={wide ? 'shared-wide' : ''}>
      <label htmlFor={control.id}>{title}</label>
      {multiline ? <textarea {...control} rows={key === 'personal_introduction' ? 5 : 2} /> : <input {...control} />}
    </div>;
  }
  const grid = (list: Key[]) => editing
    ? <div className="shared-grid">{list.map(field)}</div>
    : <dl className="shared-grid">{list.map(field)}</dl>;
  const body = <>
    {grid(core)}
    {groups.map(([title, list]) => <details key={title}>
      <summary>{title}</summary>
      {grid(list)}
    </details>)}
  </>;
  return <section className="account-box shared-profile" aria-label="个人资料">
    <div className="account-row">
      <h2>个人资料</h2>
      {!editing && <button type="button" onClick={onOpen} disabled={disabled}>编辑个人资料</button>}
    </div>
    <p>使用他山账号登录的关联网站可读取这份资料。各站使用的字段不同。报名仍需在相应网站确认，已提交的记录不会自动改写。</p>
    <form className={editing ? 'account-edit' : undefined} onSubmit={save}>
      <fieldset disabled={busy}>{body}</fieldset>
      {error && <div className="account-warning" role="alert">{error}</div>}
      {conflicts.map(key => <div className="shared-conflict" key={key}>
        <strong>{label(key)}</strong>
        <p>最新资料　{display(base[key])}</p>
        <p>本次填写　{display(draft[key])}</p>
        <div className="account-actions">
          <button type="button" onClick={() => resolve(key, true)}>使用最新资料</button>
          <button type="button" onClick={() => resolve(key, false)}>保留本次填写</button>
        </div>
      </div>)}
      {!!custom.trim() && <p>请先添加或清空自定义身份。</p>}
      {editing && <div className="account-actions">
        <button type="button" disabled={busy} onClick={() => {
          if (!dirty || window.confirm('确定放弃尚未保存的个人资料吗？')) { reset(); onClose(); }
        }}>取消</button>
        <button className="primary" type="submit" disabled={busy || !keys.length || !!conflicts.length || !!custom.trim()}>
          {busy ? '保存中…' : '保存资料'}
        </button>
      </div>}
    </form>
  </section>;
}
