import type { MLModel } from '@/interfaces/ml-model.interface';
import type { MLModelVersion } from '@/services/mlModels';

/** The version picker's value for a node that follows the Active version. */
export const FOLLOW_ACTIVE = 'active';

type VersionSummary = Pick<MLModelVersion, 'id' | 'version_number' | 'stage'>;

const STAGE_LABELS: Record<MLModelVersion['stage'], string> = {
  active: 'Active',
  candidate: 'Candidate',
  retired: 'Retired',
};

export const activeVersion = <T extends VersionSummary>(versions: T[] | undefined): T | undefined =>
  versions?.find((version) => version.stage === 'active');

/**
 * Whether a node may be pinned to the version: the Active one, or one that has
 * been Active. A version that was never promoted goes live only by a promotion.
 */
export const canPin = (version: VersionSummary & Pick<MLModelVersion, 'has_been_active'>): boolean =>
  version.stage === 'active' || !!version.has_been_active;

/** "v3 · Candidate", and "· promote it first" for one a node can't be pinned to. */
export const versionOptionLabel = (version: VersionSummary & Pick<MLModelVersion, 'has_been_active'>): string =>
  `v${version.version_number} · ${STAGE_LABELS[version.stage] ?? version.stage}${canPin(version) ? '' : ' · promote it first'}`;

/** "Follow the Active version (v3)", or without the number while it is unknown. */
export const followActiveLabel = (versions: VersionSummary[] | undefined): string => {
  const active = activeVersion(versions);
  return active ? `Follow the Active version (v${active.version_number})` : 'Follow the Active version';
};

/**
 * The model as the node will use it: a pinned version's inputs and inference
 * settings, or the model's own (its Active version's) when the node follows it.
 */
export const modelForVersion = (
  model: MLModel | null,
  version: Pick<MLModelVersion, 'features' | 'inference_params'> | undefined
): MLModel | null => {
  if (!model || !version) return model;
  return {
    ...model,
    features: version.features,
    inference_params: (version.inference_params ?? undefined) as MLModel['inference_params'],
  };
};

/**
 * The card's Version row. A pinned node names its version, and says when it is
 * no longer Active or a candidate; a following node names the Active version.
 */
export const cardVersionText = (
  pinnedVersionId: string | undefined,
  pinnedVersionNumber: number | undefined,
  versions: VersionSummary[] | undefined
): string => {
  if (!pinnedVersionId) {
    const active = activeVersion(versions);
    return active ? `Active (v${active.version_number})` : 'Active version';
  }
  const pinned = versions?.find((version) => version.id === pinnedVersionId);
  const number = pinned?.version_number ?? pinnedVersionNumber;
  const name = number !== undefined ? `v${number}` : 'A version';
  if (versions && !pinned) return `${name}, pinned · not found`;
  if (pinned?.stage === 'retired') return `${name}, pinned · retired`;
  if (pinned?.stage === 'active') return `${name}, pinned · Active now`;
  return `${name}, pinned`;
};

/** The inputs that have a value, for the card. */
export const mappedInputs = (inferenceInputs: Record<string, string> | undefined): Record<string, string> =>
  Object.fromEntries(
    Object.entries(inferenceInputs ?? {}).filter(([, value]) => typeof value === 'string' && value.trim() !== '')
  );

/**
 * The card's Inputs row: how many inputs have a value, then each mapping,
 * e.g. "2 of 3 mapped · hour ← {{start.hour}}, day ← 3". Empty when the node has no inputs.
 */
export const mappedInputsText = (inferenceInputs: Record<string, string> | undefined): string => {
  const total = Object.keys(inferenceInputs ?? {}).length;
  if (total === 0) return '';
  const mapped = Object.entries(mappedInputs(inferenceInputs));
  if (mapped.length === 0) return `0 of ${total} mapped`;
  return `${mapped.length} of ${total} mapped · ${mapped.map(([name, value]) => `${name} ← ${value.trim()}`).join(', ')}`;
};

/** What a node keeps when its model is replaced: a version belongs to its old model. */
export const clearPinnedVersion = (data: Record<string, unknown>): void => {
  delete data.modelVersionId;
  delete data.modelVersionNumber;
};
