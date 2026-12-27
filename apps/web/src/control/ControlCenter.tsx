import { useCallback, useContext, useEffect, useRef, useState } from 'react';
import { Face } from '../face/Face';
import { faceOf } from '../face/expressions';
import { errorMessage, useI18n } from '../i18n';
import { Icon } from '../icons';
import { LanguageSwitch } from '../LanguageSwitch';
import { setReducedMotion, useMotion } from '../motion';
import { addressOf, HOME, SECTION_GROUPS, type Section, type SectionGroup } from '../route';
import { SpokenLanguage } from '../spoken';
import { statusOf } from '../Stage';
import type { Pebbo } from '../voice/usePebbo';
import { controlApi, type Person, type VoiceClaim } from './api';
import { ApprovalNotice, ApprovalProblems, Approvals } from './Approvals';
import { Calendar } from './Calendar';
import { Compute } from './Compute';
import { Devices } from './Devices';
import { focusIfLost, focusSectionTitle, SECTION_TITLE_ID } from '../focus';
import { Instances } from './Instances';
import { Integrations } from './Integrations';
import { Memories } from './Memories';
import { OwnerSetup, People, VoiceClaims } from './People';
import { Phones } from './Phones';
import { Providers } from './Providers';
import { Relay } from './Relay';
import { Reminders } from './Reminders';
import { Routines } from './Routines';
import { routinesApi } from './routinesApi';
import { Shell } from './shell';
import { Panel, Switch } from './ui';
import { useApprovals, type ApprovalsState } from './useApprovals';
import { useResource, type Run } from './useResource';

const REFRESH_MS = 4000;

const readHousehold = async () => {
  const [people, claims] = await Promise.all([controlApi.people(), controlApi.voiceClaims()]);
  return { people, claims };
};

interface ControlCenterProps {
  section: Section;
  pebbo: Pebbo;
}

/** The web control centre: everything Pebbo knows, does and is connected to. */
export function ControlCenter(props: ControlCenterProps) {
  return (
    <Shell>
      <Frame {...props} />
    </Shell>
  );
}

function Frame({ section, pebbo }: ControlCenterProps) {
  const { language, t } = useI18n();
  const household = useResource(readHousehold, REFRESH_MS);
  // Read in every section, because a request waits only for a few minutes.
  const approvals = useApprovals();
  const { label, intro } = t.control.sections[section];
  // A core that refuses access is still there.
  const reachable = household.loadError === undefined || errorMessage(language, t, household.loadError).kind !== 'unreachable';

  // A new section starts at the top, for the eyes and for screen readers.
  useEffect(() => {
    window.scrollTo?.({ top: 0 });
    focusSectionTitle();
  }, [section]);

  return (
    <div className="control">
      <button type="button" className="skip-link" onClick={focusSectionTitle}>
        {t.control.skip}
      </button>
      <Rail section={section} pebbo={pebbo} reachable={reachable} locked={household.data?.people.length === 0} />
      <main className="control-main" aria-labelledby={SECTION_TITLE_ID}>
        <header className="control-title">
          <h1 id={SECTION_TITLE_ID} tabIndex={-1}>
            {label}
          </h1>
          <p>{intro}</p>
        </header>
        <ApprovalNotice approvals={approvals} here={section === 'approvals'} silent={household.loadError !== undefined} />
        <ApprovalProblems approvals={approvals} here={section === 'approvals'} />
        {section !== 'routines' && household.data?.people.length ? <RoutineNotice /> : null}
        <Panel area={t.control.sections.people.label} resource={household}>
          {({ people, claims }) =>
            people.length === 0 ? (
              <OwnerSetup run={household.run} />
            ) : (
              <>
                <VoiceClaims claims={claims} people={people} run={household.run} />
                <SectionContent section={section} people={people} claims={claims} run={household.run} approvals={approvals} stale={household.loadError !== undefined} />
              </>
            )
          }
        </Panel>
      </main>
    </div>
  );
}

function RoutineNotice() {
  const { t } = useI18n();
  const { data, loadError } = useResource(routinesApi.routines, 60_000);
  if (loadError !== undefined || !data?.some((routine) => routine.needs_review || routine.waiting_for_owner)) return null;
  return (
    <p className="answer">
      <a href={addressOf('routines')}>{t.routines.waitingNotice}</a>
    </p>
  );
}

interface SectionProps {
  section: Section;
  people: Person[];
  claims: VoiceClaim[];
  run: Run;
  approvals: ApprovalsState;
  /** The page says above that it is not up to date. */
  stale: boolean;
}

function SectionContent({ section, people, claims, run, approvals, stale }: SectionProps) {
  switch (section) {
    case 'people':
      return <People people={people} claims={claims} run={run} />;
    case 'memories':
      return <Memories people={people} />;
    case 'reminders':
      return <Reminders people={people} />;
    case 'approvals':
      return <Approvals approvals={approvals} above={JSON.stringify([stale, claims])} />;
    case 'routines':
      return <Routines people={people} approvals={approvals.current} />;
    case 'calendar':
      return <Calendar people={people} />;
    case 'devices':
      return (
        <>
          <Devices />
          <Phones people={people} />
          <Relay />
        </>
      );
    case 'integrations':
      return <Integrations />;
    case 'compute':
      return (
        <>
          <Compute />
          <Providers people={people} />
        </>
      );
    case 'instances':
      return <Instances />;
  }
}

/** The navigation is made of Pebbo's screen. On narrow windows it folds into a bar with a menu. */
function Rail({ section, pebbo, reachable, locked }: { section: Section; pebbo: Pebbo; reachable: boolean; locked: boolean }) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  const bar = useRef<HTMLDivElement>(null);
  const menuButton = useRef<HTMLButtonElement>(null);
  const home = useRef<HTMLAnchorElement>(null);
  const connected = pebbo.status === 'connected';
  const wasConnected = useRef(connected);
  const close = useCallback(() => setOpen(false), []);

  useEffect(close, [section, close]);

  // The open menu would cover what the Tab key moves on to. It stays open for a mouse or a finger:
  // what is pressed next to it would move away before the click.
  useEffect(() => {
    if (!open) return undefined;
    let tabbed = false;
    const onInput = (event: Event) => {
      tabbed = event instanceof KeyboardEvent && event.key === 'Tab';
    };
    const onFocus = ({ target }: FocusEvent) => {
      if (tabbed && target instanceof Node && !bar.current?.contains(target)) close();
    };
    document.addEventListener('keydown', onInput, true);
    document.addEventListener('pointerdown', onInput, true);
    document.addEventListener('focusin', onFocus);
    return () => {
      document.removeEventListener('keydown', onInput, true);
      document.removeEventListener('pointerdown', onInput, true);
      document.removeEventListener('focusin', onFocus);
    };
  }, [open, close]);

  // The button to mute is gone when the conversation ends. The way to wake Pebbo again is next to it.
  useEffect(() => {
    if (wasConnected.current && !connected) focusIfLost(home.current);
    wasConnected.current = connected;
  }, [connected]);

  return (
    <div
      ref={bar}
      className="rail on-screen"
      data-open={open}
      onKeyDown={(event) => {
        if (event.key !== 'Escape' || !open) return;
        setOpen(false);
        menuButton.current?.focus();
      }}
    >
      <a ref={home} className="rail-pebbo" href={HOME}>
        <Face face={reachable ? faceOf(pebbo) : 'offline'} mouthLevel={reachable ? pebbo.mouthLevel : undefined} />
        <span>
          <span className="rail-back">
            <Icon name="back" />
            {t.control.back}
          </span>
          <span className="rail-status">{reachable ? statusOf(pebbo, t).title : t.control.corePresence.offline}</span>
        </span>
      </a>

      {/* Pebbo keeps listening while the control centre is open, so muting must be possible here too. */}
      {connected && (
        <button type="button" className="rail-mute" aria-pressed={pebbo.muted} onClick={pebbo.toggleMute}>
          <Icon name={pebbo.muted ? 'mic-off' : 'mic'} />
          <span>{t.face.mute}</span>
        </button>
      )}

      {!locked && (
        <button
          ref={menuButton}
          type="button"
          className="rail-menu"
          aria-expanded={open}
          aria-controls="control-navigation"
          onClick={() => setOpen(!open)}
        >
          {t.control.menu}
          <Icon name={open ? 'close' : 'chevron'} />
        </button>
      )}

      <div className="rail-body" id="control-navigation">
        {!locked && (
          <nav aria-label={t.control.title}>
            {(Object.keys(SECTION_GROUPS) as SectionGroup[]).map((group) => (
              <div key={group} className="rail-group">
                <p id={`group-${group}`}>{t.control.groups[group]}</p>
                <ul aria-labelledby={`group-${group}`}>
                  {SECTION_GROUPS[group].map((id) => (
                    <li key={id}>
                      <a href={addressOf(id)} aria-current={id === section ? 'page' : undefined} onClick={close}>
                        <Icon name={id} />
                        {t.control.sections[id].label}
                      </a>
                    </li>
                  ))}
                </ul>
              </div>
            ))}
          </nav>
        )}
        <DisplaySettings />
        <p className="rail-core" data-reachable={reachable}>
          {reachable ? t.control.corePresence.online : t.control.corePresence.offline}
        </p>
      </div>
    </div>
  );
}

function DisplaySettings() {
  const { t } = useI18n();
  const { reduced, fromSystem } = useMotion();
  const spoken = useContext(SpokenLanguage);
  return (
    <section className="display-settings" aria-label={t.control.display}>
      <LanguageSwitch />
      <p className="rail-note">
        {t.language.note} {spoken && t.language.spoken[spoken]}
      </p>
      <Switch
        label={t.motion.label}
        checked={reduced}
        disabled={fromSystem}
        {...(fromSystem ? { hint: t.motion.fromSystem } : {})}
        onChange={setReducedMotion}
      />
    </section>
  );
}
