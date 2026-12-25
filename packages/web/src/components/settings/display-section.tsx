"use client";

import { useEffect, useState } from "react";
import { useTranslations } from "next-intl";
import { useRouter } from "next/navigation";
import { parseRepoOrder, repoOrderCookie, type RepoOrder } from "@/lib/repo-order";
import { toast } from "sonner";
import { browserTimeZone } from "@repowise-dev/ui/lib/format";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@repowise-dev/ui/ui/select";
import { SettingsRow, SettingsRows, TimeZoneField, useSaveState } from "@repowise-dev/ui/settings";
import { Switch } from "@repowise-dev/ui/ui/switch";
import { DEFAULT_WEEKEND_PRESET, WEEKEND_PRESETS } from "@repowise-dev/ui/stats";
import {
  CHAT_DOCK_VISIBILITY_EVENT,
  config,
  setChatAskControlsHidden,
  setChatDockHidden,
  setChatSelectionAskHidden,
} from "@/lib/config";
import {
  AUTO_TIME_ZONE,
  DETECTED_TIME_ZONE_COOKIE,
  TIME_ZONE_COOKIE,
  readCookie,
  resolveViewerTimeZone,
  timeZoneCookie,
} from "@/i18n/time-zone";

/** Keys of the three chat switches, in the order a reader meets them: the dock
 *  first, then the two controls it gates. The copy lives under
 *  `settings.display.chat*` and is read inside the component, so the entries
 *  follow the active locale instead of being frozen at module load. */
const CHAT_SWITCH_KEYS = ["dock", "ask", "selection"] as const;

type ChatSwitchKey = (typeof CHAT_SWITCH_KEYS)[number];

/** Storage behaviour per switch: how each reads and writes its hidden flag. */
const CHAT_SWITCH_BEHAVIOUR: Record<
  ChatSwitchKey,
  { read: () => boolean; write: (shown: boolean) => void }
> = {
  dock: {
    read: () => !config.getChatDockHidden(),
    write: (shown) => setChatDockHidden(!shown),
  },
  ask: {
    read: () => !config.getChatAskControlsHidden(),
    write: (shown) => setChatAskControlsHidden(!shown),
  },
  selection: {
    read: () => !config.getChatSelectionAskHidden(),
    write: (shown) => setChatSelectionAskHidden(!shown),
  },
};

/** Reader-local display preferences for the stats surfaces. */
export function DisplaySection({ initialRepoOrder = "default" }: { initialRepoOrder?: RepoOrder }) {
  const [repoOrder, setRepoOrder] = useState(initialRepoOrder);
  const [weekend, setWeekend] = useState(DEFAULT_WEEKEND_PRESET.id);
  const [timeZone, setTimeZone] = useState(AUTO_TIME_ZONE);
  const [detectedZone, setDetectedZone] = useState("UTC");
  const router = useRouter();
  const [chatShown, setChatShown] = useState<Record<ChatSwitchKey, boolean>>({
    dock: true,
    ask: true,
    selection: true,
  });
  const [savedRow, setSavedRow] = useState<string | null>(null);
  const save = useSaveState();
  const t = useTranslations("settings");
  /** The three switches, with their copy taken from the active locale. */
  const chatSwitches: {
    key: ChatSwitchKey;
    label: string;
    hint: string;
    ariaLabel: string;
    read: () => boolean;
    write: (shown: boolean) => void;
  }[] = [
    {
      key: "dock",
      label: t("display.chatDockLabel"),
      hint: t("display.chatDockHint"),
      ariaLabel: t("display.chatDockAria"),
      ...CHAT_SWITCH_BEHAVIOUR.dock,
    },
    {
      key: "ask",
      label: t("display.chatAskLabel"),
      hint: t("display.chatAskHint"),
      ariaLabel: t("display.chatAskAria"),
      ...CHAT_SWITCH_BEHAVIOUR.ask,
    },
    {
      key: "selection",
      label: t("display.chatSelectionLabel"),
      hint: t("display.chatSelectionHint"),
      ariaLabel: t("display.chatSelectionAria"),
      ...CHAT_SWITCH_BEHAVIOUR.selection,
    },
  ];

  // Read after mount so SSR and the first client render agree.
  useEffect(() => {
    setWeekend(config.getWeekend() || DEFAULT_WEEKEND_PRESET.id);
    setTimeZone(resolveViewerTimeZone(readCookie(TIME_ZONE_COOKIE), undefined).preference);
    setDetectedZone(browserTimeZone());
  }, []);

  // The same two listeners the affordances themselves use: `storage` covers
  // another tab, the custom event covers this one. Without them these switches
  // would keep showing a choice another surface has already changed.
  useEffect(() => {
    const sync = () =>
      setChatShown({
        dock: CHAT_SWITCH_BEHAVIOUR.dock.read(),
        ask: CHAT_SWITCH_BEHAVIOUR.ask.read(),
        selection: CHAT_SWITCH_BEHAVIOUR.selection.read(),
      });
    sync();
    window.addEventListener(CHAT_DOCK_VISIBILITY_EVENT, sync);
    window.addEventListener("storage", sync);
    return () => {
      window.removeEventListener(CHAT_DOCK_VISIBILITY_EVENT, sync);
      window.removeEventListener("storage", sync);
    };
  }, []);

  /** These write to this browser and cannot fail; the tick says it took. */
  function markSaved(row: string) {
    setSavedRow(row);
    void save.track(() => Promise.resolve());
  }

  const tick = (row: string) => (savedRow === row ? { saveState: save.state } : {});

  function handleChange(v: string) {
    setWeekend(v);
    config.setWeekend(v);
    markSaved("weekend");
  }


  /** The zone lives in cookies the server reads, so a refresh re-renders every
   *  date, server and client, in the new zone. That redraw remounts this page
   *  (see `DisplayTimeZone`), so a toast confirms it instead of the row tick. */
  function handleTimeZoneChange(next: string) {
    setTimeZone(next);
    document.cookie = timeZoneCookie(TIME_ZONE_COOKIE, next);
    const shown = next === AUTO_TIME_ZONE ? browserTimeZone() : next;
    if (next === AUTO_TIME_ZONE) {
      document.cookie = timeZoneCookie(DETECTED_TIME_ZONE_COOKIE, shown);
    }
    toast.success(t("display.timeZoneSaved", { zone: shown }));
    router.refresh();
  }

  function handleChatChange(
    entry: { key: ChatSwitchKey; write: (shown: boolean) => void },
    shown: boolean,
  ) {
    // Goes through the helper, not `config` directly: the affordances are
    // mounted on a different route and need the event to notice. The event
    // also drives this component's own sync, so there is no optimistic state
    // that could drift from storage.
    entry.write(shown);
    markSaved(entry.key);
  }

  return (
      <SettingsRows>
        <SettingsRow
          label={t("display.timeZoneLabel")}
          htmlFor="time-zone"
          hint={t("display.timeZoneHint")}
        >
          <TimeZoneField
            id="time-zone"
            ariaLabel={t("display.timeZoneAria")}
            value={timeZone}
            detected={detectedZone}
            onChange={handleTimeZoneChange}
            labels={{
              auto: (zone) => t("display.timeZoneAuto", { zone }),
              autoValue: (zone) => t("display.timeZoneAutoValue", { zone }),
              placeholder: t("display.timeZoneSearch"),
              noMatch: t("display.timeZoneNoMatch"),
            }}
            className="w-full sm:w-64"
          />
        </SettingsRow>
        <SettingsRow
          label={t("display.weekendLabel")}
          htmlFor="weekend-preset"
          hint={t("display.weekendHint")}
          {...tick("weekend")}
        >
          <Select value={weekend} onValueChange={handleChange}>
            <SelectTrigger id="weekend-preset" className="w-full sm:w-64">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {WEEKEND_PRESETS.map((p) => (
                <SelectItem key={p.id} value={p.id}>
                  {t(`copy.weekend.${p.id}`)}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </SettingsRow>
        <SettingsRow
          label={t("display.repoOrderLabel")}
          htmlFor="repo-order"
          hint={t("display.repoOrderHint")}
          {...tick("repo-order")}
        >
          <Select
            value={repoOrder}
            onValueChange={(value) => {
              const next = parseRepoOrder(value);
              document.cookie = repoOrderCookie(next);
              setRepoOrder(next);
              markSaved("repo-order");
              router.refresh();
            }}
          >
            <SelectTrigger id="repo-order" className="w-full sm:w-64">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="default">{t("display.repoOrderDefault")}</SelectItem>
              <SelectItem value="alphabetical">{t("display.repoOrderAlphabetical")}</SelectItem>
            </SelectContent>
          </Select>
        </SettingsRow>
        {chatSwitches.map((entry) => {
          // The dock gates the other two, so their switches cannot act while it
          // is hidden. Say why rather than leaving a live-looking control.
          const gated = entry.key !== "dock" && !chatShown.dock;
          return (
            <SettingsRow
              key={entry.key}
              inline
              {...tick(entry.key)}
              label={entry.label}
              hint={
                gated
                  ? t("display.chatGatedHint", { hint: entry.hint })
                  : entry.hint
              }
            >
              <Switch
                checked={chatShown[entry.key] && !gated}
                disabled={gated}
                onCheckedChange={(shown) => handleChatChange(entry, shown)}
                aria-label={entry.ariaLabel}
              />
            </SettingsRow>
          );
        })}
      </SettingsRows>
  );
}
