import { useId } from "react";

import { formatDurationSeconds } from "../lib/format";
import { TIME_UNITS, type TimeUnit } from "../lib/schedule";

export function DurationInput({
  label,
  amount,
  unit,
  onAmountChange,
  onUnitChange,
  minSeconds,
  maxSeconds,
  hint,
  error,
}: {
  label: string;
  amount: string;
  unit: TimeUnit;
  onAmountChange: (value: string) => void;
  onUnitChange: (unit: TimeUnit) => void;
  minSeconds: number;
  maxSeconds: number;
  hint?: string;
  error?: string | null;
}) {
  const inputId = useId();
  const hintId = useId();
  const errorId = useId();
  const describedBy = [hint ? hintId : null, error ? errorId : null].filter(Boolean).join(" ");

  return (
    <div className="field">
      <label className="field-label" htmlFor={inputId}>
        {label}
      </label>
      <div className="duration-row">
        <input
          id={inputId}
          type="number"
          inputMode="numeric"
          min={0}
          step={1}
          value={amount}
          onChange={(event) => onAmountChange(event.target.value)}
          aria-invalid={error ? true : undefined}
          aria-describedby={describedBy || undefined}
        />
        <select
          aria-label={`${label} unit`}
          value={unit}
          onChange={(event) => onUnitChange(Number(event.target.value) as TimeUnit)}
        >
          {TIME_UNITS.map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}
            </option>
          ))}
        </select>
      </div>
      {hint ? (
        <p className="field-hint" id={hintId}>
          {hint}
        </p>
      ) : null}
      <p className="field-hint">
        Allowed: {formatDurationSeconds(minSeconds)} to {formatDurationSeconds(maxSeconds)}.
      </p>
      {error ? (
        <p className="field-error" id={errorId} role="alert">
          {error}
        </p>
      ) : null}
    </div>
  );
}
