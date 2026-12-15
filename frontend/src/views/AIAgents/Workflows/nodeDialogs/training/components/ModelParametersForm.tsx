import React, { useState } from "react";
import { Plus, X } from "lucide-react";
import { Button } from "@/components/button";
import { Label } from "@/components/label";
import { RichInput } from "@/components/richInput";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/select";
import { ModelParameterSpec } from "@/services/mlModels";
import {
  ChoiceField,
  formatParameterValue,
  parseParameterValue,
  withParameter,
} from "../modelSettings";

const NOT_SET = "__not_set__";
const CUSTOM = "__custom__";

interface ChoiceFieldInputProps {
  field: ChoiceField;
  parameters: Record<string, unknown>;
  onChange: (parameters: Record<string, unknown>) => void;
  hint: string;
}

/** Objective or class weights: a select over modelParameters[field.param]. */
export const ChoiceFieldInput: React.FC<ChoiceFieldInputProps> = ({
  field,
  parameters,
  onChange,
  hint,
}) => {
  const value = parameters[field.param];
  const known = typeof value === "string" && field.options.some((o) => o.value === value);
  // A value set before these fields (e.g. class weights per class as a dict)
  // stays as it is: shown, kept on save, and replaceable.
  const custom = value !== undefined && !known;
  return (
    <div className="space-y-2">
      <Label>{field.label}</Label>
      <Select
        value={custom ? CUSTOM : known ? (value as string) : NOT_SET}
        onValueChange={(next) => {
          if (next === CUSTOM) return;
          onChange(withParameter(parameters, field.param, next === NOT_SET ? undefined : next));
        }}
      >
        <SelectTrigger className="w-full">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          <SelectItem value={NOT_SET}>Default</SelectItem>
          {field.options.map((o) => (
            <SelectItem key={o.value} value={o.value}>
              {o.label}
            </SelectItem>
          ))}
          {custom && (
            <SelectItem value={CUSTOM}>Custom: {formatParameterValue(value)}</SelectItem>
          )}
        </SelectContent>
      </Select>
      <p className="text-xs text-muted-foreground">
        {hint} Sets <code>{field.param}</code>.
      </p>
    </div>
  );
};

interface ModelParametersFormProps {
  space: Record<string, ModelParameterSpec>;
  parameters: Record<string, unknown>;
  // Keys with their own field above (objective, class weights).
  dedicated: Set<string>;
  onChange: (parameters: Record<string, unknown>) => void;
  tuning: boolean;
}

function rangeHint(spec: ModelParameterSpec): string {
  if (spec.type === "categorical") return "";
  const nullable = spec.nullable ? ", or None" : "";
  return `${spec.low} – ${spec.high}${nullable}`;
}

/**
 * Model Parameters as a form instead of JSON: one row per parameter the
 * search knows for this model, then any other parameter by name. An empty
 * row is not fixed: the search tunes it, or the model uses its default.
 */
export const ModelParametersForm: React.FC<ModelParametersFormProps> = ({
  space,
  parameters,
  dedicated,
  onChange,
  tuning,
}) => {
  const [newName, setNewName] = useState("");
  const known = Object.keys(space);
  const others = Object.keys(parameters).filter((k) => !space[k] && !dedicated.has(k));

  const setValue = (param: string, value: unknown) => onChange(withParameter(parameters, param, value));

  const addOther = () => {
    const name = newName.trim();
    if (!name || name in parameters || space[name]) return;
    onChange({ ...parameters, [name]: "" });
    setNewName("");
  };

  return (
    <div className="space-y-3">
      <div className="space-y-0.5">
        <Label>Parameters</Label>
        <p className="text-xs text-muted-foreground">
          {tuning
            ? "Leave a parameter empty to let Tuning search it. A value set here is fixed and not searched."
            : "Leave a parameter empty to use the model's default."}
        </p>
      </div>

      {known.map((param) => {
        const spec = space[param];
        const value = parameters[param];
        return (
          <div key={param} className="grid grid-cols-[minmax(0,1fr)_minmax(0,1.2fr)] items-center gap-3">
            <Label htmlFor={`param-${param}`} className="truncate font-mono text-xs">
              {param}
            </Label>
            {spec.type === "categorical" ? (
              <Select
                value={value === undefined ? NOT_SET : formatParameterValue(value)}
                onValueChange={(next) =>
                  setValue(
                    param,
                    next === NOT_SET
                      ? undefined
                      : spec.choices.find((c) => formatParameterValue(c) === next)
                  )
                }
              >
                <SelectTrigger id={`param-${param}`} className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value={NOT_SET}>{tuning ? "Search" : "Default"}</SelectItem>
                  {spec.choices.map((choice) => (
                    <SelectItem key={formatParameterValue(choice)} value={formatParameterValue(choice)}>
                      {formatParameterValue(choice)}
                    </SelectItem>
                  ))}
                  {value !== undefined &&
                    !spec.choices.some((c) => formatParameterValue(c) === formatParameterValue(value)) && (
                      <SelectItem value={formatParameterValue(value)}>
                        {formatParameterValue(value)}
                      </SelectItem>
                    )}
                </SelectContent>
              </Select>
            ) : (
              <ParameterTextInput
                id={`param-${param}`}
                value={value}
                placeholder={`${tuning ? "Search" : "Default"} (${rangeHint(spec)})`}
                onChange={(next) => setValue(param, next)}
              />
            )}
          </div>
        );
      })}

      {others.map((param) => (
        <div key={param} className="grid grid-cols-[minmax(0,1fr)_minmax(0,1.2fr)_auto] items-center gap-3">
          <Label htmlFor={`param-${param}`} className="truncate font-mono text-xs">
            {param}
          </Label>
          <ParameterTextInput
            id={`param-${param}`}
            value={parameters[param]}
            placeholder="Value"
            onChange={(next) => setValue(param, next === undefined ? "" : next)}
          />
          <Button
            type="button"
            variant="ghost"
            size="sm"
            className="h-7 w-7 p-0"
            aria-label={`Remove ${param}`}
            onClick={() => setValue(param, undefined)}
          >
            <X className="h-4 w-4" />
          </Button>
        </div>
      ))}

      <div className="flex items-center gap-2">
        <RichInput
          value={newName}
          onChange={(e) => setNewName(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              addOther();
            }
          }}
          placeholder="Other parameter name, e.g. min_child_weight"
          className="w-full font-mono text-xs"
        />
        <Button type="button" variant="outline" size="sm" onClick={addOther} disabled={!newName.trim()}>
          <Plus className="mr-1 h-4 w-4" />
          Add
        </Button>
      </div>
    </div>
  );
};

/**
 * A parameter typed as text (number, true/false, None, JSON or text). Keeps
 * what is typed while editing, and stores the parsed value.
 */
const ParameterTextInput: React.FC<{
  id: string;
  value: unknown;
  placeholder: string;
  onChange: (value: unknown) => void;
}> = ({ id, value, placeholder, onChange }) => {
  const [text, setText] = useState(formatParameterValue(value));
  const [editing, setEditing] = useState(false);
  return (
    <RichInput
      id={id}
      value={editing ? text : formatParameterValue(value)}
      placeholder={placeholder}
      onFocus={() => {
        setText(formatParameterValue(value));
        setEditing(true);
      }}
      onBlur={() => setEditing(false)}
      onChange={(e) => {
        setText(e.target.value);
        onChange(parseParameterValue(e.target.value));
      }}
      className="w-full font-mono text-xs"
    />
  );
};
