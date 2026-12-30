// The one icon for each app page, so a nav row, its page header and any link to
// the page agree. No "use client" and no package imports: server components
// read it too.
import {
  Activity,
  BarChart3,
  BookOpen,
  Boxes,
  DollarSign,
  Files,
  FlaskConical,
  Gauge,
  GitCommitHorizontal,
  GitPullRequestArrow,
  HeartPulse,
  Info,
  Lightbulb,
  MessageSquare,
  Network,
  Settings,
  Shield,
  Users,
  Wrench,
  type LucideIcon,
} from "lucide-react";

export const VIEW_ICONS = {
  about: Info,
  overview: Activity,
  chat: MessageSquare,
  review: GitPullRequestArrow,
  docs: BookOpen,
  architecture: Boxes,
  knowledgeGraph: Network,
  files: Files,
  codeHealth: HeartPulse,
  refactoring: Wrench,
  production: Gauge,
  tests: FlaskConical,
  security: Shield,
  ownership: Users,
  commits: GitCommitHorizontal,
  decisions: Lightbulb,
  stats: BarChart3,
  usage: DollarSign,
  settings: Settings,
} satisfies Record<string, LucideIcon>;

export type ViewKey = keyof typeof VIEW_ICONS;
