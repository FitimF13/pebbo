import { useI18n, type Messages } from '../i18n';
import type { Person } from './api';
import { Field } from './ui';

/** Something belongs to one person or, without a person, to the household. */
export function ownerName(people: Person[], personId: number | null, t: Messages): string {
  if (personId === null) return t.common.household;
  return people.find((person) => person.id === personId)?.name ?? t.common.unknown;
}

const HOUSEHOLD = 'household';

export function OwnerField({ people, value, onChange }: { people: Person[]; value: number | null; onChange(value: number | null): void }) {
  const { t } = useI18n();
  return (
    <Field label={t.common.owner}>
      <select
        value={value ?? HOUSEHOLD}
        onChange={(event) => onChange(event.target.value === HOUSEHOLD ? null : Number(event.target.value))}
      >
        {people.map((person) => (
          <option key={person.id} value={person.id}>
            {person.name}
          </option>
        ))}
        <option value={HOUSEHOLD}>{t.common.household}</option>
      </select>
    </Field>
  );
}
