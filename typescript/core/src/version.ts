/** A parsed contract version, MAJOR.MINOR.PATCH. */
export interface ContractVersion {
  readonly major: number;
  readonly minor: number;
  readonly patch: number;
}

// At most 15 digits per part, so `Number` is exact (CONTRACT.md §1.3).
const VERSION =
  /^(0|[1-9][0-9]{0,14})\.(0|[1-9][0-9]{0,14})\.(0|[1-9][0-9]{0,14})$/;

/**
 * Parses a MAJOR.MINOR.PATCH string; undefined when malformed (CONTRACT.md
 * §1.3).
 */
export function parseContractVersion(
  version: string,
): ContractVersion | undefined {
  const match = VERSION.exec(version);
  if (match === null) return undefined;
  const [major, minor, patch] = match.slice(1).map(Number) as [
    number,
    number,
    number,
  ];
  return { major, minor, patch };
}

/**
 * Tells whether two versions share MAJOR.MINOR below 1.0.0, or MAJOR from there
 * on (CONTRACT.md §1.4).
 */
export function isCompatibleContract(a: string, b: string): boolean {
  const left = parseContractVersion(a);
  const right = parseContractVersion(b);
  if (left === undefined || right === undefined) return false;
  if (left.major !== right.major) return false;
  return left.major > 0 || left.minor === right.minor;
}
