import { cookies } from "next/headers";
import { parseRepoOrder, REPO_ORDER_COOKIE } from "./repo-order";

export async function getRepoOrder() {
  return parseRepoOrder((await cookies()).get(REPO_ORDER_COOKIE)?.value);
}
