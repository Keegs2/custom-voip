/**
 * StepBlanks — "Fill in the blanks": one of the mold's own steps (B2), its
 * fields rendered generically. The bot's name sits on the first part, since
 * it's the one thing every bot has.
 */
import type { AnswerValue, Mold, MoldStep, ValidationIssue } from '../../../../types/bots';
import type { DraftState } from '../../types';
import { issuesFor } from '../../issues';
import { forbiddenIn } from '../../format';
import { autoUrgentFor, renameRouteInAnswers, routeIdsOutside, routesInAnswers } from '../../values';
import { FieldRenderer, type RendererContext } from '../fields/FieldRenderer';
import { FieldShell } from '../fields/FieldShell';

interface StepBlanksProps {
  mold: Mold;
  step: MoldStep;
  partIndex: number;
  draft: DraftState;
  issues: readonly ValidationIssue[];
  customerId: number;
  readOnly: boolean;
  update: (patch: Partial<DraftState> | ((prev: DraftState) => Partial<DraftState>)) => void;
  onFieldEdited: (root: string, key: string) => void;
}

export function StepBlanks({ mold, step, partIndex, draft, issues, customerId, readOnly, update, onFieldEdited }: StepBlanksProps) {
  const routesField = mold.steps.flatMap((s) => s.fields.map((f) => ({ f, s }))).find((x) => x.f.type === 'routes');
  const ctx: RendererContext = {
    customerId,
    mode: 'guided',
    idPrefix: 'bab-f',
    readOnly,
    routes: routesInAnswers(mold, draft.answers),
    routesHint: routesField ? `${routesField.s.title} → ${routesField.f.label}` : 'the destinations',
    onRenameRoute: (oldId, newId) =>
      update((prev) => ({ answers: renameRouteInAnswers(mold, prev.answers, oldId, newId) })),
    routeIdsOutside: (fieldId) => routeIdsOutside(mold, draft.answers, fieldId),
    autoDetailFor: (fieldId) => autoUrgentFor(mold, draft.answers, fieldId),
  };

  const setAnswer = (key: string, v: AnswerValue) => {
    update((prev) => ({ answers: { ...prev.answers, [key]: v } }));
    onFieldEdited('answers', key);
  };

  return (
    <div className="bab-fields">
      {partIndex === 0 && (
        <div data-field="name">
          <FieldShell
            id="bab-f-name"
            label="What should we call this bot?"
            help="Only you see this name, on your Build-a-Bot pages. Callers never hear it."
            required
            issues={issuesFor(issues, 'name', '').map((i) => ({ path: '', message: i.message }))}
            counter={{ length: draft.name.length, max: 80 }}
            localIssue={forbiddenIn(draft.name)}
          >
            {(a11y) => (
              <input
                id="bab-f-name"
                className="dl-input bab-input"
                value={draft.name}
                maxLength={80}
                disabled={readOnly}
                aria-describedby={a11y.describedBy}
                aria-invalid={a11y.invalid || undefined}
                onChange={(e) => {
                  update({ name: e.target.value });
                  onFieldEdited('name', '');
                }}
              />
            )}
          </FieldShell>
          {!draft.name.trim() && <p className="bab-help">Give it a name, like “Front desk”.</p>}
        </div>
      )}
      {step.fields.length === 0 && <p className="bab-help">Nothing to fill in here. Continue when you&apos;re ready.</p>}
      {step.fields.map((field) => (
        <div key={field.id} data-field={field.id}>
          <FieldRenderer
            field={field}
            value={draft.answers[field.id]}
            onChange={(v) => setAnswer(field.id, v)}
            issues={issuesFor(issues, 'answers', field.id)}
            ctx={ctx}
            idBase="bab-f"
          />
        </div>
      ))}
    </div>
  );
}
