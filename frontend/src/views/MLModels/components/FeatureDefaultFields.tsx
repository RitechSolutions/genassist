import React from "react";

import { Input } from "@/components/ui/input";
import { Label } from "@/components/label";
import { cn } from "@/lib/utils";
import { defaultFieldError, enteredText, readDefaultField } from "../helpers/featureDefaults";

/** One default value field per model feature. */
export const FeatureDefaultFields: React.FC<{
  features: string[];
  texts: Record<string, string>;
  onChange: (feature: string, text: string) => void;
  error?: string;
  className?: string;
}> = ({ features, texts, onChange, error: formError, className }) => (
  <fieldset className={cn("min-w-0", className)} aria-describedby="feature-defaults-help">
    <legend className="text-sm font-medium">Feature defaults</legend>
    <p id="feature-defaults-help" className="mt-1.5 text-xs text-muted-foreground">
      Optional. Used when an input is missing at prediction. Leave a field empty for no default. Put a number in quotes
      to keep it as text.
    </p>
    {features.length === 0 ? (
      <p className="mt-3 text-sm text-muted-foreground">Add the features first.</p>
    ) : (
      <div className="mt-3 grid max-h-96 grid-cols-1 gap-3 overflow-y-auto p-1 sm:grid-cols-2">
        {features.map((feature, index) => {
          const text = enteredText(texts, feature);
          const error = defaultFieldError(text);
          const isText = !error && typeof readDefaultField(text) === "string";
          return (
          <div key={feature} className="min-w-0 space-y-1">
            <Label htmlFor={`feature-default-${index}`} className="block truncate text-xs" title={feature}>
              {feature}
            </Label>
            <Input
              id={`feature-default-${index}`}
              value={text}
              placeholder="No default"
              aria-invalid={!!error}
              aria-describedby={error || isText ? `feature-default-${index}-note` : undefined}
              onChange={(event) => onChange(feature, event.target.value)}
              // Enter moves on from a value here; it shouldn't save a half-filled form.
              onKeyDown={(event) => {
                if (event.key === "Enter") event.preventDefault();
              }}
            />
            {(error || isText) && (
              <p
                id={`feature-default-${index}-note`}
                className={cn("text-xs", error ? "text-red-500" : "text-muted-foreground")}
              >
                {error ?? "Saved as text, not as a number."}
              </p>
            )}
          </div>
          );
        })}
      </div>
    )}
    {formError && <p className="mt-1 text-sm text-red-500">{formError}</p>}
  </fieldset>
);
