"use client";

import { createContext, useContext } from "react";

/** The host supplies localized settings copy. Other surfaces retain their own defaults. */
type SettingsCopy = (key: string, fallback: string, values?: Record<string, string | number>) => string;
export const SettingsCopyContext = createContext<SettingsCopy>((_, fallback) => fallback);
export const useSettingsCopy = () => useContext(SettingsCopyContext);
