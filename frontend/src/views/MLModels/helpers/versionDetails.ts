/**
 * A model version's file and inputs, read from the version itself and
 * not its recipe, so migrated and edited versions show them too.
 */
import type { MLModelVersion } from "@/services/mlModels";
import { modelTypeLabel } from "./modelTypes";
import {
  ComparedRow,
  ComparedSection,
  compareVersions,
  RecipeRow,
  RecipeSection,
  recipeSections,
  versionSections,
} from "./recipe";

export type VersionDetails = Pick<
  MLModelVersion,
  | "pkl_file_id"
  | "pkl_file"
  | "file_name"
  | "file_sha256"
  | "model_type"
  | "features"
  | "target_variable"
  | "inference_params"
  | "training_metrics"
  | "recipe"
> &
  Partial<Pick<MLModelVersion, "score_note">>;

/** Where a version came from. */
export const SOURCE_LABEL: Record<MLModelVersion["source"], string> = {
  training: "Trained",
  upload: "Uploaded file",
  edit: "Edited",
  migration: "Existing model",
};

const SECTION_TITLE = "File and inputs";
const NONE = "—";
const CHECKSUM_LENGTH = 12;

const fileName = (v: VersionDetails): string => v.file_name || "Not available";
const checksum = (v: VersionDetails): string => v.file_sha256?.slice(0, CHECKSUM_LENGTH) || "Not recorded";
const featureList = (features: string[]): string => features.join(", ") || NONE;

/** Defaults in feature order. Text is quoted, so "1" and 1 read differently. */
function defaultRows(v: VersionDetails): RecipeRow[] {
  const defaults = v.inference_params?.featureDefaults;
  if (typeof defaults !== "object" || defaults === null || Array.isArray(defaults)) return [];
  const position = (name: string) => {
    const index = v.features.indexOf(name);
    return index === -1 ? v.features.length : index;
  };
  return Object.entries(defaults)
    .sort(([a], [b]) => position(a) - position(b))
    .map(([name, value]) => ({ label: `Default for ${name}`, value: JSON.stringify(value) }));
}

/** The inference settings a version is served with, besides its features. */
function settingRows(v: VersionDetails): RecipeRow[] {
  const baseline = v.inference_params?.ratioBaselineColumn;
  return [
    ...defaultRows(v),
    ...(v.inference_params?.useTrainingFills === true
      ? [{ label: "Other missing inputs", value: "Filled with training values" }]
      : []),
    ...(typeof baseline === "string" && baseline ? [{ label: "Ratio baseline column", value: baseline }] : []),
  ];
}

export function fileAndInputs(v: VersionDetails): RecipeSection {
  return {
    title: SECTION_TITLE,
    rows: [
      { label: "File name", value: fileName(v) },
      { label: "Checksum (SHA-256)", value: checksum(v), ...(v.file_sha256 ? { title: v.file_sha256 } : {}) },
      { label: "Model type", value: modelTypeLabel(v.model_type) },
      { label: "Target", value: v.target_variable },
      { label: `Features (${v.features.length})`, value: featureList(v.features) },
      ...settingRows(v),
    ],
  };
}

export interface VersionDetailTab {
  id: string;
  label: string;
  sections: RecipeSection[];
  /** Shown when the version has none of it. */
  empty: string;
}

/** A version's detail by tab: its file and inputs, its scores next to the baseline's, its recipe. */
export function versionDetailTabs(v: VersionDetails): VersionDetailTab[] {
  return [
    { id: "inputs", label: SECTION_TITLE, sections: [fileAndInputs(v)], empty: "" },
    {
      id: "scores",
      label: "Scores",
      sections: versionSections(v.training_metrics, null, v.score_note),
      empty: "This version has no scores.",
    },
    {
      id: "recipe",
      label: "Recipe",
      sections: recipeSections(v.recipe),
      empty: "No recipe. Only versions made by Train Model since recipes were recorded have one.",
    },
  ];
}

/** Retrains keep the same file name, so the checksum decides; without both, the stored file does. */
function sameFile(a: VersionDetails, b: VersionDetails): boolean {
  if (a.file_sha256 && b.file_sha256) return a.file_sha256 === b.file_sha256;
  if (a.pkl_file_id || b.pkl_file_id) return a.pkl_file_id === b.pkl_file_id;
  return a.pkl_file === b.pkl_file;
}

function featureRows(a: VersionDetails, b: VersionDetails): ComparedRow[] {
  const values: [string, string] = [featureList(a.features), featureList(b.features)];
  const onlyIn = (x: VersionDetails, y: VersionDetails) => x.features.filter((name) => !y.features.includes(name));
  const only: [string[], string[]] = [onlyIn(a, b), onlyIn(b, a)];
  const added = only[0].length > 0 || only[1].length > 0;
  const differs = values[0] !== values[1];
  return [
    { label: differs && !added ? "Features (order differs)" : "Features", values, differs },
    ...(added
      ? [{ label: "Only in this version", values: [featureList(only[0]), featureList(only[1])] as [string, string], differs: true }]
      : []),
  ];
}

export function compareFileAndInputs(a: VersionDetails, b: VersionDetails): ComparedSection {
  const row = (label: string, left: string, right: string, differs = left !== right): ComparedRow => ({
    label,
    values: [left, right],
    differs,
  });
  const [left, right] = [settingRows(a), settingRows(b)];
  const labels = [...new Set([...left, ...right].map((r) => r.label))];
  const value = (rows: RecipeRow[], label: string) => rows.find((r) => r.label === label)?.value ?? NONE;
  return {
    title: SECTION_TITLE,
    rows: [
      row("File name", fileName(a), fileName(b)),
      row("Checksum (SHA-256)", checksum(a), checksum(b), !sameFile(a, b)),
      row("Model type", modelTypeLabel(a.model_type), modelTypeLabel(b.model_type)),
      row("Target", a.target_variable, b.target_variable),
      ...featureRows(a, b),
      ...labels.map((label) => row(label, value(left, label), value(right, label))),
    ],
  };
}

/** Two versions side by side: file and inputs, then scores and recipe. */
export function compareVersionDetails(a: VersionDetails, b: VersionDetails): ComparedSection[] {
  return [
    compareFileAndInputs(a, b),
    ...compareVersions(
      { metrics: a.training_metrics, recipe: a.recipe, scoreNote: a.score_note },
      { metrics: b.training_metrics, recipe: b.recipe, scoreNote: b.score_note }
    ),
  ];
}
