import type { Health } from "./api";

/** What the page knows about the local service. */
export type ServiceState = { status: "checking" } | { status: "ok"; health: Health } | { status: "down" };

/**
 * The state after a health check was answered. An unchanged answer returns the
 * same object, so a routine check does not make the page draw again.
 */
export function serviceAnswered(current: ServiceState, health: Health): ServiceState {
  if (current.status === "ok" && JSON.stringify(current.health) === JSON.stringify(health)) return current;
  return { status: "ok", health };
}

/** The state after a request could not reach the service. */
export function serviceUnreachable(current: ServiceState): ServiceState {
  return current.status === "down" ? current : { status: "down" };
}
