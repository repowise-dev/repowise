"use client";

/**
 * The bar above a list: search, choices and dropdowns on one hairline, with no
 * boxes. Compose `ListSearch`, `Segmented variant="line"` and `ListSelect`
 * inside `ListToolbar`, in that order.
 */

import { useRef, type ComponentProps, type ReactNode } from "react";
import * as SelectPrimitive from "@radix-ui/react-select";
import { ChevronDown, Search, X } from "lucide-react";
import { cn } from "../lib/cn";
import { Select, SelectContent, SelectValue } from "../ui/select";
import { BAR_FOCUS } from "./segmented";

const HAIRLINE = "border-[var(--color-border-hover)]";

/**
 * `md` (44px) heads a page, `sm` (36px) a list inside the app. The parts read
 * the height from `--bar-h` and overlap the row's hairline by a pixel, so an
 * underline replaces it. On a phone the search takes its own line, and both
 * sizes are 44px tall, for touch.
 */
export function ListToolbar({
  size = "md",
  className,
  children,
}: {
  size?: "md" | "sm";
  className?: string;
  children: ReactNode;
}) {
  return (
    <div
      className={cn(
        "flex flex-wrap gap-x-5 border-b text-[14px] text-[var(--color-text-secondary)] [--bar-h:2.75rem] sm:flex-nowrap sm:gap-x-7",
        HAIRLINE,
        // A small bar is the table's top edge at every width.
        size === "sm" ? "sm:text-[13px] sm:[--bar-h:2.25rem]" : "max-sm:border-b-0",
        className,
      )}
    >
      {children}
    </div>
  );
}

/**
 * The search field. Leave out `value` for a plain form field, such as the one a
 * server renders before its page hydrates.
 */
export function ListSearch({
  label,
  value,
  onChange,
  className,
  ...input
}: Omit<ComponentProps<"input">, "value" | "onChange" | "type" | "aria-label" | "ref"> & {
  /** The field's accessible name. */
  label: string;
  value?: string;
  onChange?: (value: string) => void;
}) {
  const ref = useRef<HTMLInputElement>(null);
  return (
    <div
      className={cn(
        "relative -mb-px flex h-[var(--bar-h)] w-full min-w-0 items-center border-b transition-colors focus-within:border-[var(--color-text-primary)] sm:w-auto sm:flex-1 sm:not-focus-within:border-transparent",
        HAIRLINE,
        className,
      )}
    >
      <Search
        aria-hidden
        className="pointer-events-none absolute left-0 h-4 w-4 text-[var(--color-text-tertiary)]"
      />
      {/* 16px on a phone, or iOS zooms the page on focus. The line under the
          field is its focus mark, so the global ring is off. */}
      <input
        ref={ref}
        type="search"
        aria-label={label}
        {...(value === undefined ? {} : { value })}
        {...(onChange ? { onChange: (e) => onChange(e.target.value) } : {})}
        className="h-full w-full min-w-0 appearance-none bg-transparent pl-[26px] text-[16px] text-[var(--color-text-primary)] outline-hidden! placeholder:text-[var(--color-text-tertiary)] sm:text-[length:inherit] [&::-webkit-search-cancel-button]:hidden"
        {...input}
      />
      {value && (
        <button
          type="button"
          aria-label="Clear search"
          onClick={() => {
            onChange?.("");
            ref.current?.focus();
          }}
          className={cn(
            BAR_FOCUS,
            "flex h-full w-11 shrink-0 items-center justify-center text-[var(--color-text-tertiary)] transition-colors after:inset-x-0 hover:text-[var(--color-text-primary)] max-sm:-mr-3.5 sm:w-7",
          )}
        >
          <X aria-hidden className="h-3.5 w-3.5" />
        </button>
      )}
    </div>
  );
}

export interface ListSelectOption<T extends string> {
  value: T;
  label: string;
  /** How many rows the option holds, on the right of the menu. */
  count?: number;
}

// Radix refuses an empty value, which is how "no filter" is usually spelled.
const EMPTY = "__empty__";

/** A dropdown as plain text and a chevron. The first option is the resting one; any other reads as set. */
export function ListSelect<T extends string>({
  label,
  value,
  options,
  onChange,
  menuClassName,
}: {
  /** The dropdown's accessible name. */
  label: string;
  value: T;
  options: ListSelectOption<T>[];
  onChange: (value: T) => void;
  /** For a page that pins a palette: the menu renders in `<body>`, outside it. */
  menuClassName?: string;
}) {
  return (
    <Select
      value={value || EMPTY}
      onValueChange={(next) => onChange((next === EMPTY ? "" : next) as T)}
    >
      <SelectPrimitive.Trigger
        aria-label={label}
        className={cn(
          BAR_FOCUS,
          "-mb-px flex h-[var(--bar-h)] min-w-0 items-center gap-1.5 whitespace-nowrap border-b-[1.5px] border-transparent transition-colors hover:text-[var(--color-text-primary)] data-[state=open]:text-[var(--color-text-primary)] max-sm:ml-auto max-sm:min-w-11 max-sm:justify-end sm:shrink-0",
          value !== options[0]?.value && "font-medium text-[var(--color-text-primary)]",
        )}
      >
        {/* Named here rather than by Radix, which has no text to show until the menu has mounted. */}
        <span className="truncate">
          <SelectValue>{options.find((o) => o.value === value)?.label ?? value}</SelectValue>
        </span>
        <ChevronDown aria-hidden className="h-3.5 w-3.5 shrink-0 text-[var(--color-text-tertiary)]" />
      </SelectPrimitive.Trigger>
      <SelectContent
        align="end"
        className={cn(
          "max-h-[min(24rem,var(--radix-select-content-available-height))] min-w-[12rem] rounded-lg",
          HAIRLINE,
          menuClassName,
        )}
      >
        {options.map((o) => (
          <SelectPrimitive.Item
            key={o.value}
            value={o.value || EMPTY}
            className="flex cursor-default select-none items-center justify-between gap-6 rounded-[5px] px-2.5 py-1.5 text-[13px] text-[var(--color-text-secondary)] outline-none! data-[highlighted]:bg-[var(--color-selection-wash)] data-[highlighted]:text-[var(--color-text-primary)] data-[state=checked]:font-medium data-[state=checked]:text-[var(--color-text-primary)] max-sm:min-h-11"
          >
            <SelectPrimitive.ItemText>{o.label}</SelectPrimitive.ItemText>
            {o.count !== undefined && (
              <span className="font-normal tabular-nums text-[var(--color-text-tertiary)]">
                {o.count.toLocaleString()}
              </span>
            )}
          </SelectPrimitive.Item>
        ))}
      </SelectContent>
    </Select>
  );
}
