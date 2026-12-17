import { fireEvent, render, screen } from "@testing-library/react";
import type { StatsChronotype, StatsHighlights, StatsPunchCard } from "@repowise-dev/types/stats";
import { describe, expect, it } from "vitest";
import { contributorArchetype, repoArchetype } from "../../src/stats/archetype";
import { ArrivalsTimeline } from "../../src/stats/arrivals-timeline";
import { ChronotypeList } from "../../src/stats/chronotype-list";
import { ChurnLedger } from "../../src/stats/churn-ledger";
import { joinDayNames, type StatsLabels } from "../../src/stats/labels";
import { LanguageSplit } from "../../src/stats/language-split";
import { ageLabel, gapLabel, hourLabel, momentum } from "../../src/stats/numbers";
import { OriginBlock } from "../../src/stats/origin-block";
import { PunchCard } from "../../src/stats/punch-card";
import { RecordsList } from "../../src/stats/records-list";
import { StatsReport } from "../../src/stats/stats-report";
import { weekendDaysFor } from "../../src/stats/weekend";

const CUSTOM_LABELS: StatsLabels = {
  weekdays: ["Lundi", "Mardi", "Mercredi", "Jeudi", "Vendredi", "Samedi", "Dimanche"],
  weekdaysShort: ["Lun", "Mar", "Mer", "Jeu", "Ven", "Sam", "Dim"],
  hourLabel: (h) => `${h}h`,
  joinTwoDays: (a, b) => `${a} & ${b}`,
  dateRange: (start, end) => `${start} -> ${end}`,
  daysUnit: (n) => (n === 1 ? "jour" : "jours"),
  hoursUnit: (n) => (n === 1 ? "heure" : "heures"),
  yearsUnit: (n) => (n === 1 ? "an" : "ans"),
  commitsUnit: () => "validations",
  sentenceSeparator: " | ",

  momentumRecentOnly: "dans les 90 derniers jours",
  momentumSame: (prior) => `egal a ${prior} avant`,
  momentumUp: (prior) => `en hausse depuis ${prior}`,
  momentumDown: (prior) => `en baisse depuis ${prior}`,
  momentumCompare: (recent, prior) => `${recent} contre ${prior}`,
  momentumSteady: "Stable",
  underAnHourValue: "Moins",
  underAnHourUnit: "d'une heure",

  archetypeWeekendProjectName: "Projet Week-end",
  archetypeWeekendProjectBecause: (pct, days) => `WP ${pct}% sur ${days}`,
  archetypeNightShiftName: "Equipe de Nuit",
  archetypeNightShiftBecause: (pct) => `NS ${pct}% nuit`,
  archetypeDawnPatrolName: "Patrouille Aube",
  archetypeDawnPatrolBecause: (pct) => `DP ${pct}% aube`,
  archetypeWeekendWorkshopName: "Atelier Week-end",
  archetypeWeekendWorkshopBecause: (pct, days) => `WW ${pct}% sur ${days}`,
  archetypeOfficeHoursName: "Heures de Bureau",
  archetypeOfficeHoursBecause: (pct) => `OH ${pct}% bureau`,
  archetypeAlwaysOnName: "Toujours Actif",
  archetypeAlwaysOnBecause: (hours) => `AO ${hours} heures`,
  archetypeSteadyStateName: "Regime Stable",
  archetypeSteadyStateBecause: (day) => `SS pic ${day}`,

  contributorNightOwlName: "Oiseau de Nuit",
  contributorNightOwlBecause: (pct) => `CN ${pct}% nuit`,
  contributorDawnPatrolName: "Matinal",
  contributorDawnPatrolBecause: (pct) => `CD ${pct}% matin`,
  contributorWeekendWarriorName: "Guerrier Week-end",
  contributorWeekendWarriorBecause: (pct) => `CW ${pct}% week-end`,
  contributorNineToFiverName: "Bureau 9-18",
  contributorNineToFiverBecause: (pct) => `C9 ${pct}% bureau`,
  contributorClockworkName: "Horloge",
  contributorClockworkBecause: (hours) => `CC ${hours}h`,
  contributorTheCloserName: "Finisseur",
  contributorTheCloserBecause: (hour) => `CF pic ${hour}`,
  contributorAfternoonRegularName: "Apres-midi",
  contributorAfternoonRegularBecause: (hour) => `CA pic ${hour}`,
  contributorDaylightName: "Diurne",
  contributorDaylightBecause: (hour) => `CL pic ${hour}`,

  originRootCommit: ({ date, subject, author, quote }) => (
    <>
      Origine {date}
      {subject ? <> : {quote(subject)}</> : null}
      {author ? <> par {author}</> : null}
    </>
  ),

  punchCardAriaLabel: "Rythme de code",
  punchCardTitle: "Quand le travail a lieu",
  punchCardClockLocal: "Heure locale de l'auteur",
  punchCardClockUtc: "Heures UTC",
  punchCardGridAriaLabel: "Grille des validations par jour et heure",
  punchCardCellReadout: ({ day, hour, commits, pct, bold }) => (
    <>
      Cellule {bold(`${day} ${hour}`)} : {commits} ({pct}%)
    </>
  ),
  punchCardPeakReadout: ({ day, hour, commits, bold }) => (
    <>
      Pic {bold(`${day} ${hour}`)} ({commits})
    </>
  ),
  punchCardFooterLocal: "Note horloge locale.",
  punchCardFooterUtc: "Note horloge UTC.",
  punchCardWeekendShareLabel: "Part week-end",
  punchCardWeekendShare: ({ pct, days, bold }) => (
    <>
      {bold(`${pct}%`)} sur {days}
    </>
  ),
  punchCardQuietHoursLabel: "Heures calmes",
  punchCardQuietHoursPartial: ({ commits, from, to, bold }) => (
    <>
      Aucun des {commits} entre {bold(from)} et {bold(to)}
    </>
  ),
  punchCardQuietHoursAll: ({ from, to, bold }) => (
    <>
      Jamais entre {bold(from)} et {bold(to)}
    </>
  ),
  punchCardBusiestWeekdayLabel: "Jour le plus actif",
  punchCardBusiestWeekday: ({ day, commits, bold }) => (
    <>
      {bold(day)} ({commits})
    </>
  ),

  ledgerAriaLabel: "Journal des lignes",
  ledgerTitle: "Le grand livre",
  ledgerSentence: (count, strong) => (
    <>
      Sur 100 lignes, {strong(`${count} retirees`)}
    </>
  ),
  ledgerBarAriaLabel: ({ standing, written, deleted }) =>
    `Barre ${standing}/${written}/${deleted}`,
  ledgerStandingItem: (count) => `${count} restantes`,
  ledgerTakenBackItem: (count) => `${count} retirees`,
  ledgerWrittenItem: (count) => `${count} ecrites`,

  recordsAriaLabel: "Palmares",
  recordsTitle: "Palmares",
  recordsCountSummary: (count) => `${count} records hors tests`,
  recordsColRecord: "Record-FR",
  recordsColHolder: "Detenteur",
  recordsColFigure: "Chiffre",
  recordsGroupFunctions: "Fonctions",
  recordsGroupFiles: "Fichiers",
  recordsGroupCommits: "Validations",
  recordsGroupCommitsScoped: (scope) => `Validations (${scope})`,
  recordInFile: (file) => `dans ${file}`,
  recordLongestFunction: "Fonction la plus longue",
  recordMostComplexSymbol: "Symbole le plus complexe",
  recordMostPatchedFunction: "Fonction la plus corrigee",
  recordMostPatchedSub: (file) => `dans ${file}, lignes actuelles`,
  recordLongestName: "Nom le plus long",
  recordMostReusedName: "Nom le plus reutilise",
  recordMostReusedSub: "fonctions partagees",
  recordDocumentedSymbols: "Symboles documentes",
  recordDocumentedPrimary: "Symboles avec docstring",
  recordDocumentedSub: ({ documented, total, asyncPct }) =>
    `${documented}/${total} doc, ${asyncPct}% async`,
  recordMostChangedFile: "Fichier le plus modifie",
  recordMostImportedFile: "Fichier le plus importe",
  recordMostCentralFile: "Fichier le plus central",
  recordMostCentralSub: "par centralite",
  recordLargestFile: "Plus grand fichier",
  recordGnarliestFile: "Fichier le plus complexe",
  recordGnarliestSub: "complexite maximale",
  recordDayOneFiles: "Depuis le premier jour",
  recordDayOnePrimary: "Fichiers du commit initial",
  recordDayOneSub: (total) => `sur ${total} complets`,
  recordLargestCycle: "Plus grand cycle",
  recordLargestCyclePrimary: "Boucle d'imports",
  recordLargestCycleSub: (count) => `${count} cycles au total`,
  recordBiggestCommit: "Plus gros commit",
  recordBiggestCommitSub: (files) => `sur ${files} fichiers`,
  recordWidestCommit: "Commit le plus large",
  recordWidestCommitSub: (lines) => `${lines} lignes modifiees`,
  recordBiggestCleanup: "Plus grand nettoyage",
  recordBiggestCleanupSub: (added, deleted) => `+${added} / -${deleted}`,
  unitLines: "lignes",
  unitComplexity: "complexite",
  unitCharacters: "caracteres",
  unitFunctions: "fonctions",
  unitImporters: "importeurs",
  unitFiles: "fichiers",
  filesUnit: (count) => (count === 1 ? "fichier" : "fichiers"),
  unitLinesNetRemoved: "lignes nettes retirees",

  languagesAriaLabel: "Langages",
  languagesTitle: "Langages",
  languagesByFileCount: "Par nombre de fichiers",

  arrivalsAriaLabel: "Arrivees des contributeurs",
  arrivalsTitle: "Arrivees",
  arrivalsFirstSeenTitle: "Premiere apparition",
  arrivalsPeopleCount: (count) => `${count} personnes`,
  arrivalsChartAriaLabel: ({ count, first, last }) => `Courbe ${count} de ${first} a ${last}`,
  arrivalsPartialNote: (date) => `Fenetre depuis ${date}.`,

  chronotypeAriaLabel: "Habitudes horaires",
  chronotypeTitle: "Qui code a quelle heure",
  chronotypeSubtitle: (minCommits) => `Heure locale · seuil ${minCommits}`,
  chronotypeCommits: (commits) => `${commits} validations`,
  chronotypeStripAriaLabel: (name) => `Bande horaire de ${name}`,
  chronotypePeaksAround: (hour) => `pic vers ${hour}`,
  chronotypePlainNightOwl: "Nocturne",
  chronotypePlainEarlyBird: "Matinal simple",
  chronotypePlainDaylight: "Journee",

  thisRepo: "Ce depot",
  asOf: (date) => `Au ${date}`,
  headlineArchetype: (name, archetype, strong) => (
    <>
      {name} fonctionne comme {strong(archetype)}
    </>
  ),
  headlineSize: (name, size, strong) => (
    <>
      {name} est un {strong(size)}
    </>
  ),
  sizeClass: (size) => ({
    name: `Taille:${size.name}`,
    blurb: `Description:${size.blurb}`,
  }),
  indexStorage: (size) => `Index occupe ${size}.`,
  scopeComplete: (range) => `Tous les commits, ${range}.`,
  scopePartial: (commits, total, range) => `Derniers ${commits}/${total}, ${range}.`,
  gaugeLinesOfCode: "Lignes de code",
  gaugeAge: "Age-FR",
  sinceDate: (date) => `depuis ${date}`,
  gaugePeople: "Personnes",
  gaugePeopleSub: "ont contribue",
  gaugeActiveDays: "Jours actifs",
  gaugeActiveDaysPartial: (commits) => `dans les ${commits} derniers`,
  gaugeActiveDaysAll: "avec au moins un commit",
  gaugeTests: "Tests-FR",
  perHundredUnit: "pour 100",
  gaugeTestsSub: "lignes de source",
  gaugeTakenBack: "Retirees",
  gaugeTakenBackSub: "lignes ecrites",
  tempoTitle: "Cadence",
  latestCommits: (commits) => `${commits} derniers commits`,
  latestCount: (commits) => `derniers ${commits}`,
  gaugeLongestStreak: "Plus longue serie",
  gaugeLongestSilence: "Plus long silence",
  gaugeBusiestDay: "Jour le plus charge",
  busiestDayWithMonth: (date, month, total) => `${date} (mois ${month}: ${total})`,
  gaugeCodeHalfLife: "Demi-vie du code",
  gaugeCodeHalfLifeSub: "Moitie des fichiers inchanges",
  gaugeLast90Days: "90 derniers jours",
  paceBefore: "avant",
  paceLast90: "90j",
  chronotypesUnavailable: "Horaires locaux indisponibles.",
};

function makeWeekendWorkshopMatrix(): number[][] {
  return Array.from({ length: 7 }, (_, wd) =>
    Array.from(
      { length: 24 },
      (_, h) => (h < 8 ? 0 : wd >= 5 ? 4 : 3) + (wd === 5 && h === 11 ? 20 : 0),
    ),
  );
}

function makeRichPayload(): StatsHighlights {
  const m = makeWeekendWorkshopMatrix();
  const total = m.flat().reduce((a, b) => a + b, 0);
  const nightHours = Array<number>(24).fill(0);
  nightHours[23] = 40;
  nightHours[14] = 10;
  const weekdays = [10, 10, 10, 10, 10, 0, 0];

  const smallHours = Array<number>(24).fill(0);
  smallHours[10] = 12;
  const smallWeekdays = [0, 0, 12, 0, 0, 0, 0];

  return {
    repo: { id: "r1", name: "demo" },
    scale: {
      file_count: 500,
      symbol_count: 4000,
      module_count: 6,
      total_nloc: 40_000,
      test_nloc: 10_000,
      language_count: 2,
      languages: [
        { language: "typescript", file_count: 80 },
        { language: "python", file_count: 20 },
      ],
      size_class: { name: "Town", blurb: "A lively town.", nloc: 40_000 },
    },
    origin: {
      first_commit_at: "2024-03-01T10:00:00Z",
      first_commit_author: "Ada",
      first_commit_subject: "Initial commit",
      last_commit_at: "2025-06-15T10:00:00Z",
      age_days: 471,
      total_commits: 1200,
      contributor_count: 14,
    },
    churn: {
      lines_added: 120_000,
      lines_deleted: 30_000,
      net: 90_000,
      deleted_per_hundred: 25,
    },
    rhythm: {
      window: {
        commits: 1200,
        first_at: "2024-03-01T10:00:00Z",
        last_at: "2025-06-15T10:00:00Z",
        complete: true,
      },
      punch_card: {
        matrix: m,
        peak: { weekday: 5, hour: 11, count: 24 },
        busiest_weekday: 5,
        peak_hour: 11,
        total,
        timezone_mode: "author_local",
      },
      velocity: { recent_90d: 180, prior_90d: 100, pct_change: 80 },
      busiest_month: { month: "2025-05", total: 220 },
      busiest_day: { date: "2025-05-10", commits: 42 },
      longest_streak: { days: 12, start: "2025-01-01", end: "2025-01-12" },
      longest_silence: { hours: 72, start: "2024-08-01", end: "2024-08-04" },
      active_days: 200,
      code_half_life_days: 30,
    },
    people: {
      owner_count: 5,
      contributor_count: 14,
      single_owner_files: 10,
      silo_count: 1,
      truck_factor: 2,
      chronotypes: [
        {
          name: "NightDev",
          commits: 50,
          peak_hour: 23,
          label: "night_owl",
          night_pct: 80,
          early_pct: 0,
          hour_commits: nightHours,
          weekday_commits: weekdays,
        },
        {
          name: "NewDev",
          commits: 12,
          peak_hour: 10,
          label: "early_bird",
          night_pct: 0,
          early_pct: 0,
          hour_commits: smallHours,
          weekday_commits: smallWeekdays,
        },
      ],
      arrivals: [
        { name: "Ada", first_commit_at: "2024-03-01T10:00:00Z" },
        { name: "Grace", first_commit_at: "2024-06-01T10:00:00Z" },
      ],
    },
    records: {
      longest_function: { name: "runAll", file_path: "src/run.ts", lines: 320 },
      most_complex_symbol: { name: "parseTree", file_path: "src/parse.ts", complexity: 44 },
      most_patched_function: { name: "syncState", file_path: "src/sync.ts", mod_count: 18 },
      longest_name: { name: "veryLongIdentifierName", file_path: "src/ids.ts" },
      most_common_name: { name: "render", count: 9 },
      symbol_shape: {
        total: 1000,
        async_count: 150,
        async_pct: 15,
        documented_count: 420,
        documented_pct: 42,
      },
      most_changed_file: { path: "src/core.ts", commit_count: 95 },
      most_central_file: { path: "src/types.ts", pagerank: 0.4, import_count: 37 },
      largest_file: { path: "src/huge.ts", nloc: 2100 },
      gnarliest_file: { path: "src/gnarly.ts", max_ccn: 39 },
      day_one_files: { count: 1, of: 50 },
      largest_cycle: { files: 3, cycle_count: 2 },
      biggest_commit: { sha: "1111111", subject: "Big refactor", lines_changed: 4200, files_changed: 35 },
      widest_commit: { sha: "2222222", subject: "Wide touch", files_changed: 88, lines_changed: 900 },
      biggest_purge: { sha: "3333333", subject: "Drop legacy", lines_added: 10, lines_deleted: 1510 },
    },
    index_storage_bytes: 2 * 1024 * 1024,
  };
}

describe("StatsReport full custom labels", () => {
  it("renders localized headline, lead gauges, punch card, and tempo in a complete report", () => {
    const { container } = render(<StatsReport data={makeRichPayload()} labels={CUSTOM_LABELS} />);
    const text = container.textContent ?? "";

    expect(text).toContain("Au ");
    expect(text).toContain("demo fonctionne comme Atelier Week-end");
    expect(text).toContain("WW ");
    expect(text).toContain("Sam & Dim");
    expect(text).toContain("Origine ");
    expect(text).toContain("Initial commit");
    expect(text).toContain("par Ada");
    expect(text).toContain("Index occupe");

    for (const expected of [
      "Lignes de code",
      "Taille:Town",
      "Age-FR",
      "an",
      "depuis",
      "Personnes",
      "ont contribue",
      "Jours actifs",
      "avec au moins un commit",
      "Tests-FR",
      "pour 100",
      "lignes de source",
      "Retirees",
      "lignes ecrites",
    ]) {
      expect(text).toContain(expected);
    }

    expect(screen.getByRole("region", { name: "Rythme de code" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Quand le travail a lieu" })).toBeInTheDocument();
    expect(screen.getByRole("group", { name: "Grille des validations par jour et heure" })).toBeInTheDocument();
    expect(text).toContain("Heure locale de l'auteur");
    expect(text).toContain("Pic Samedi 11h (24)");
    expect(text).toContain("Tous les commits,");
    expect(text).toContain(" | Note horloge locale.");
    expect(text).toContain("Part week-end");
    expect(text).toContain("Samedi & Dimanche");
    expect(text).toContain("Heures calmes");
    expect(text).toContain("Jamais entre 0h et 8h");
    expect(text).toContain("Jour le plus actif");

    fireEvent.click(container.querySelector('[data-cell="0-9"]')!);
    expect(container.textContent).toContain("Cellule Lundi 9h : 3");

    expect(screen.getByRole("region", { name: "Cadence" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Cadence" })).toBeInTheDocument();
    for (const expected of [
      "Plus longue serie",
      "jours",
      "Plus long silence",
      "Jour le plus charge",
      "Demi-vie du code",
      "Moitie des fichiers inchanges",
      "90 derniers jours",
      "180 contre 100",
      "avant",
      "90j",
    ]) {
      expect(text).toContain(expected);
    }
  });

  it("renders localized records, churn ledger, language split, arrivals, and chronotypes", () => {
    const { container } = render(<StatsReport data={makeRichPayload()} labels={CUSTOM_LABELS} />);
    const text = container.textContent ?? "";

    expect(screen.getByRole("region", { name: "Palmares" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Palmares" })).toBeInTheDocument();
    for (const expected of [
      "15 records hors tests",
      "Record-FR",
      "Detenteur",
      "Chiffre",
      "Fonctions",
      "Fichiers",
      "Validations",
      "Fonction la plus longue",
      "dans run.ts",
      "Symbole le plus complexe",
      "Fonction la plus corrigee",
      "dans sync.ts, lignes actuelles",
      "Nom le plus long",
      "Nom le plus reutilise",
      "fonctions partagees",
      "Symboles documentes",
      "Symboles avec docstring",
      "420/1000 doc, 15% async",
      "Fichier le plus modifie",
      "Fichier le plus importe",
      "importeurs",
      "Plus grand fichier",
      "Fichier le plus complexe",
      "complexite maximale",
      "Depuis le premier jour",
      "Fichiers du commit initial",
      "sur 50 complets",
      "Plus grand cycle",
      "Boucle d'imports",
      "2 cycles au total",
      "Plus gros commit",
      "sur 35 fichiers",
      "Commit le plus large",
      "900 lignes modifiees",
      "Plus grand nettoyage",
      "+10 / -1510",
      "lignes nettes retirees",
    ]) {
      expect(text).toContain(expected);
    }

    expect(screen.getByRole("region", { name: "Journal des lignes" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Le grand livre" })).toBeInTheDocument();
    expect(screen.getByRole("img", { name: "Barre 90000/120000/30000" })).toBeInTheDocument();
    expect(text).toContain("Sur 100 lignes, 25 retirees");
    expect(text).toContain("90,000 restantes");
    expect(text).toContain("30,000 retirees");
    expect(text).toContain("120k ecrites");

    expect(screen.getByRole("region", { name: "Langages" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Langages" })).toBeInTheDocument();
    expect(text).toContain("Par nombre de fichiers");

    expect(screen.getByRole("region", { name: "Arrivees des contributeurs" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Arrivees" })).toBeInTheDocument();
    expect(text).toContain("2 personnes");

    expect(screen.getByRole("region", { name: "Habitudes horaires" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Qui code a quelle heure" })).toBeInTheDocument();
    expect(screen.getByRole("img", { name: "Bande horaire de NightDev" })).toBeInTheDocument();
    expect(text).toContain("Heure locale · seuil 25");
    expect(text).toContain("Oiseau de Nuit");
    expect(text).toContain("CN 80% nuit");
    expect(text).toContain("Matinal simple");
    expect(text).toContain("pic vers 10h");
  });

  it("replaces every default English section heading in a complete report", () => {
    render(<StatsReport data={makeRichPayload()} labels={CUSTOM_LABELS} />);
    for (const english of [
      "When the work happens",
      "Tempo",
      "Records",
      "The ledger",
      "Languages",
      "Arrivals",
      "Who keeps which hours",
    ]) {
      expect(screen.queryByRole("heading", { name: english })).not.toBeInTheDocument();
    }
  });

  it("uses size-class fallback, partial window labels, UTC clock, and chronotypesUnavailable", () => {
    const data = makeRichPayload();
    data.repo.name = "";
    const smallMatrix = Array.from({ length: 7 }, () => Array<number>(24).fill(0));
    smallMatrix[1]![15] = 10;
    data.rhythm.punch_card = {
      matrix: smallMatrix,
      peak: { weekday: 1, hour: 15, count: 10 },
      busiest_weekday: 1,
      peak_hour: 15,
      total: 10,
      timezone_mode: "utc",
    };
    data.rhythm.window = {
      commits: 10,
      first_at: "2025-05-01T00:00:00Z",
      last_at: "2025-06-01T00:00:00Z",
      complete: false,
    };
    data.people.chronotypes = [];
    data.records = {
      most_central_file: { path: "src/index.ts", pagerank: 0.9 },
      biggest_commit: { sha: "abc", subject: "Patch", lines_changed: 50, files_changed: 2 },
    };

    const { container } = render(<StatsReport data={data} labels={CUSTOM_LABELS} />);
    const text = container.textContent ?? "";

    expect(text).toContain("Ce depot est un Taille:Town");
    expect(text).toContain("Description:A lively town.");
    expect(text).toContain("dans les 10 derniers");
    expect(text).toContain("Heures UTC");
    expect(text).toContain("Note horloge UTC.");
    expect(text).toContain("Derniers 10/1200");
    expect(text).toContain("10 derniers commits");
    expect(screen.getByRole("columnheader", { name: "Validations (derniers 10)" })).toBeInTheDocument();
    expect(text).toContain("Fichier le plus central");
    expect(text).toContain("par centralite");
    expect(screen.getByRole("heading", { name: "Premiere apparition" })).toBeInTheDocument();
    expect(text).toContain("Fenetre depuis");
    expect(text).toContain("Horaires locaux indisponibles.");
  });
});

describe("Standalone components with partial custom labels", () => {
  it("ChurnLedger merges partial overrides with English defaults", () => {
    const { container } = render(
      <ChurnLedger
        data={{ lines_added: 1000, lines_deleted: 250, net: 750, deleted_per_hundred: 25 }}
        labels={{ ledgerTitle: "Custom Ledger" }}
      />,
    );
    expect(screen.getByRole("heading", { name: "Custom Ledger" })).toBeInTheDocument();
    expect(container.textContent).toContain("For every 100 lines ever written, 25 were taken back.");
    expect(container.textContent).toContain("750 standing");
  });

  it("RecordsList merges partial overrides with English defaults", () => {
    const { container } = render(
      <RecordsList
        records={{ largest_file: { path: "src/a.ts", nloc: 500 } }}
        labels={{ recordsTitle: "Hall of Fame" }}
      />,
    );
    expect(screen.getByRole("heading", { name: "Hall of Fame" })).toBeInTheDocument();
    expect(container.textContent).toContain("Largest file");
    expect(container.textContent).toContain("lines");
  });

  it("LanguageSplit merges partial overrides with English defaults", () => {
    const { container } = render(
      <LanguageSplit
        languages={[{ language: "rust", file_count: 10 }]}
        labels={{ languagesTitle: "Code Languages" }}
      />,
    );
    expect(screen.getByRole("heading", { name: "Code Languages" })).toBeInTheDocument();
    expect(container.textContent).toContain("By file count");
  });

  it("ArrivalsTimeline merges partial overrides with English defaults", () => {
    const { container } = render(
      <ArrivalsTimeline
        arrivals={[
          { name: "Ada", first_commit_at: "2024-01-01T00:00:00Z" },
          { name: "Bob", first_commit_at: "2024-02-01T00:00:00Z" },
        ]}
        labels={{ arrivalsTitle: "Newcomers" }}
      />,
    );
    expect(screen.getByRole("heading", { name: "Newcomers" })).toBeInTheDocument();
    expect(container.textContent).toContain("2 people");
  });

  it("ChronotypeList merges partial overrides with English defaults", () => {
    const hours = Array<number>(24).fill(0);
    hours[9] = 10;
    const { container } = render(
      <ChronotypeList
        people={[
          {
            name: "Dev",
            commits: 10,
            peak_hour: 9,
            label: "daylight",
            night_pct: 0,
            early_pct: 0,
            hour_commits: hours,
            weekday_commits: [10, 0, 0, 0, 0, 0, 0],
          },
        ]}
        labels={{ chronotypeTitle: "Schedule" }}
      />,
    );
    expect(screen.getByRole("heading", { name: "Schedule" })).toBeInTheDocument();
    expect(container.textContent).toContain("10 commits");
    expect(container.textContent).toContain("Daylight");
    expect(container.textContent).toContain("peaks around 9am");
  });

  it("OriginBlock renders custom labels and preserves all 4 English combinations by default", () => {
    const base = {
      first_commit_at: "2024-03-01T02:00:00Z",
      last_commit_at: null,
      age_days: null,
      total_commits: 1,
      contributor_count: 1,
    };

    const custom = render(
      <OriginBlock
        data={{ ...base, first_commit_subject: "init", first_commit_author: "Ada" }}
        labels={{ originRootCommit: CUSTOM_LABELS.originRootCommit }}
      />,
    );
    expect(custom.container.textContent).toBe("Origine Mar 1, 2024 : init par Ada");
    expect(custom.container.querySelector("q")?.textContent).toBe("init");

    const both = render(
      <OriginBlock data={{ ...base, first_commit_subject: "init", first_commit_author: "Ada" }} />,
    );
    expect(both.container.textContent).toBe("Root commit, Mar 1, 2024: init by Ada.");

    const subjectOnly = render(
      <OriginBlock data={{ ...base, first_commit_subject: "init", first_commit_author: null }} />,
    );
    expect(subjectOnly.container.textContent).toBe("Root commit, Mar 1, 2024: init.");

    const authorOnly = render(
      <OriginBlock data={{ ...base, first_commit_subject: null, first_commit_author: "Ada" }} />,
    );
    expect(authorOnly.container.textContent).toBe("Root commit, Mar 1, 2024 by Ada.");

    const dateOnly = render(
      <OriginBlock data={{ ...base, first_commit_subject: null, first_commit_author: null }} />,
    );
    expect(dateOnly.container.textContent).toBe("Root commit, Mar 1, 2024.");
  });

  it("PunchCard merges partial overrides with English defaults and handles partial quiet hours", () => {
    const matrix = Array.from({ length: 7 }, () => Array<number>(24).fill(0));
    matrix[2]![14] = 200;
    const data: StatsPunchCard = {
      matrix,
      peak: { weekday: 2, hour: 14, count: 200 },
      busiest_weekday: 2,
      peak_hour: 14,
      total: 200,
      timezone_mode: "author_local",
    };

    const { container } = render(
      <PunchCard
        data={data}
        partialCommits={500}
        labels={{
          punchCardTitle: "Rhythm Custom",
          punchCardQuietHoursPartial: CUSTOM_LABELS.punchCardQuietHoursPartial,
        }}
      />,
    );
    expect(screen.getByRole("heading", { name: "Rhythm Custom" })).toBeInTheDocument();
    expect(container.textContent).toContain("Aucun des 500 entre 3pm et 2pm");
    expect(container.textContent).toContain("Weekend share");
    expect(container.textContent).toContain("Each author's local time");
  });
});

describe("Helpers with custom labels", () => {
  const SAT_SUN = weekendDaysFor("sat-sun");

  it("localizes repoArchetype across all 7 archetypes", () => {
    const mk = () => Array.from({ length: 7 }, () => Array<number>(24).fill(0));

    const wp = mk();
    wp[5]![14] = 60;
    wp[2]![14] = 40;
    expect(repoArchetype(wp, SAT_SUN, CUSTOM_LABELS)).toEqual({
      name: "Projet Week-end",
      because: "WP 60% sur Sam & Dim",
    });

    const ns = mk();
    ns[2]![23] = 30;
    ns[2]![14] = 70;
    expect(repoArchetype(ns, SAT_SUN, CUSTOM_LABELS)).toEqual({
      name: "Equipe de Nuit",
      because: "NS 30% nuit",
    });

    const dp = mk();
    dp[2]![7] = 30;
    dp[2]![14] = 70;
    expect(repoArchetype(dp, SAT_SUN, CUSTOM_LABELS)).toEqual({
      name: "Patrouille Aube",
      because: "DP 30% aube",
    });

    const ww = mk();
    ww[5]![14] = 30;
    ww[2]![14] = 70;
    expect(repoArchetype(ww, SAT_SUN, CUSTOM_LABELS)).toEqual({
      name: "Atelier Week-end",
      because: "WW 30% sur Sam & Dim",
    });

    const oh = mk();
    [0, 1, 2, 3, 4].forEach((wd) => [10, 14].forEach((h) => (oh[wd]![h] = 10)));
    expect(repoArchetype(oh, SAT_SUN, CUSTOM_LABELS)).toEqual({
      name: "Heures de Bureau",
      because: "OH 100% bureau",
    });

    const ao = mk();
    Array.from({ length: 18 }, (_, i) => i + 6).forEach((h) => {
      [0, 1, 2, 3, 4].forEach((wd) => (ao[wd]![h] = 3));
    });
    expect(repoArchetype(ao, SAT_SUN, CUSTOM_LABELS)).toEqual({
      name: "Toujours Actif",
      because: "AO 15 heures",
    });

    const ss = mk();
    [0, 1, 2, 3, 4].forEach((wd) => [10, 14, 19, 20].forEach((h) => (ss[wd]![h] = 4)));
    ss[5]![14] = 15;
    expect(repoArchetype(ss, SAT_SUN, CUSTOM_LABELS)).toEqual({
      name: "Regime Stable",
      because: "SS pic Lundi",
    });
  });

  it("localizes contributorArchetype across all 8 archetypes", () => {
    const mkPerson = (
      hourEntries: Array<[number, number]>,
      dayEntries: Array<[number, number]>,
      peakHour: number,
    ): StatsChronotype => {
      const hour_commits = Array<number>(24).fill(0);
      for (const [h, c] of hourEntries) hour_commits[h] = c;
      const weekday_commits = Array<number>(7).fill(0);
      for (const [d, c] of dayEntries) weekday_commits[d] = c;
      return {
        name: "P",
        commits: hour_commits.reduce((a, b) => a + b, 0),
        peak_hour: peakHour,
        label: "daylight",
        night_pct: 0,
        early_pct: 0,
        hour_commits,
        weekday_commits,
      };
    };

    expect(
      contributorArchetype(mkPerson([[23, 30], [14, 70]], [[2, 100]], 14), SAT_SUN, CUSTOM_LABELS),
    ).toEqual({ name: "Oiseau de Nuit", because: "CN 30% nuit" });

    expect(
      contributorArchetype(mkPerson([[7, 30], [14, 70]], [[2, 100]], 14), SAT_SUN, CUSTOM_LABELS),
    ).toEqual({ name: "Matinal", because: "CD 30% matin" });

    expect(
      contributorArchetype(mkPerson([[14, 100]], [[5, 40], [2, 60]], 14), SAT_SUN, CUSTOM_LABELS),
    ).toEqual({ name: "Guerrier Week-end", because: "CW 40% week-end" });

    expect(
      contributorArchetype(
        mkPerson(
          [9, 10, 11, 12, 13, 14, 15, 16, 17].map((h) => [h, 10]),
          [[2, 90]],
          14,
        ),
        SAT_SUN,
        CUSTOM_LABELS,
      ),
    ).toEqual({ name: "Bureau 9-18", because: "C9 100% bureau" });

    expect(
      contributorArchetype(
        mkPerson([[18, 30], [19, 30], [20, 30]], [[2, 90]], 19),
        SAT_SUN,
        CUSTOM_LABELS,
      ),
    ).toEqual({ name: "Horloge", because: "CC 3h" });

    const spreadHours: Array<[number, number]> = [10, 11, 12, 14, 15, 18, 19, 20, 21].map((h) => [h, 10]);
    expect(
      contributorArchetype(mkPerson(spreadHours, [[2, 90]], 18), SAT_SUN, CUSTOM_LABELS),
    ).toEqual({ name: "Finisseur", because: "CF pic 18h" });

    expect(
      contributorArchetype(mkPerson(spreadHours, [[2, 90]], 14), SAT_SUN, CUSTOM_LABELS),
    ).toEqual({ name: "Apres-midi", because: "CA pic 14h" });

    expect(
      contributorArchetype(mkPerson(spreadHours, [[2, 90]], 10), SAT_SUN, CUSTOM_LABELS),
    ).toEqual({ name: "Diurne", because: "CL pic 10h" });
  });

  it("localizes momentum, gapLabel, ageLabel, hourLabel, and joinDayNames", () => {
    expect(momentum({ recent_90d: 30, prior_90d: 0, pct_change: null }, CUSTOM_LABELS)).toEqual({
      value: "30",
      unit: "validations",
      sub: "dans les 90 derniers jours",
    });
    expect(momentum({ recent_90d: 10, prior_90d: 10, pct_change: 0 }, CUSTOM_LABELS)).toEqual({
      value: "10",
      unit: "validations",
      sub: "egal a 10 avant",
    });
    expect(momentum({ recent_90d: 20, prior_90d: 10, pct_change: 100 }, CUSTOM_LABELS)).toEqual({
      value: "20",
      unit: "validations",
      sub: "en hausse depuis 10",
    });
    expect(momentum({ recent_90d: 5, prior_90d: 10, pct_change: -50 }, CUSTOM_LABELS)).toEqual({
      value: "5",
      unit: "validations",
      sub: "en baisse depuis 10",
    });
    expect(momentum({ recent_90d: 105, prior_90d: 100, pct_change: 5 }, CUSTOM_LABELS)).toEqual({
      value: "Stable",
      sub: "105 contre 100",
    });
    expect(momentum({ recent_90d: 200, prior_90d: 100, pct_change: 100 }, CUSTOM_LABELS)).toEqual({
      value: "+100%",
      sub: "200 contre 100",
    });

    expect(gapLabel(0.5, CUSTOM_LABELS)).toEqual({ value: "Moins", unit: "d'une heure" });
    expect(gapLabel(1, CUSTOM_LABELS)).toEqual({ value: "1", unit: "heure" });
    expect(gapLabel(5, CUSTOM_LABELS)).toEqual({ value: "5", unit: "heures" });
    expect(gapLabel(72, CUSTOM_LABELS)).toEqual({ value: "3", unit: "jours" });

    expect(ageLabel(1, CUSTOM_LABELS)).toEqual({ value: "1", unit: "jour" });
    expect(ageLabel(100, CUSTOM_LABELS)).toEqual({ value: "100", unit: "jours" });
    expect(ageLabel(400, CUSTOM_LABELS)).toEqual({ value: "1", unit: "an" });
    expect(ageLabel(900, CUSTOM_LABELS)).toEqual({ value: "2", unit: "ans" });

    expect(hourLabel(14, CUSTOM_LABELS)).toBe("14h");
    expect(joinDayNames([], CUSTOM_LABELS.joinTwoDays)).toBe("");
    expect(joinDayNames(["Sam"], CUSTOM_LABELS.joinTwoDays)).toBe("Sam");
    expect(joinDayNames(["Sam", "Dim"], CUSTOM_LABELS.joinTwoDays)).toBe("Sam & Dim");
  });
});
