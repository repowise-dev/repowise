import type { FileDetailGraph } from "@repowise-dev/types/files";
import { dependVerb, usersUnknown } from "./dependents-text";
import { Fig } from "./file-section";

/** Opens a sentence with how many files depend on this one, or on its package. */
export function Inbound({ graph }: { graph: Pick<FileDetailGraph, "in_degree" | "import_unit"> }) {
  const { in_degree: count, import_unit: unit } = graph;
  if (usersUnknown(count, unit)) {
    return <>An import names its {unit}, not this file, so its own users are not known</>;
  }
  return (
    <>
      <Fig>{count}</Fig> {dependVerb(count, unit)}
    </>
  );
}
