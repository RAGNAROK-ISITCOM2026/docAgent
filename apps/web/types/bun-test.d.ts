/** The slice of the bun runtime that `tests/` actually calls.
 *
 *  `@types/bun` is not a dependency of this app and is not being added: it would pull a whole
 *  runtime's surface into the typecheck for four test files. The alternative — excluding
 *  `tests/` from the project — would leave the suite that pins the trust boundary (forged
 *  identity headers, the four outbound headers, the dropped filename, the unsupported gap)
 *  unchecked by `tsc`, which is the opposite of what a typecheck is for. So the tests stay in
 *  the project and this file declares only what they use.
 *
 *  Nothing here is widened to `any`. Add a member when a test needs it, and keep it typed.
 */

declare module "bun:test" {
  /** Only the matchers these tests call. `expected` is `unknown` rather than the subject's own
   *  type because a runtime equality check compares values, not types: several of these tests
   *  deliberately assert that a value is *not* the shape the contract declares. The subject
   *  expression is still fully type-checked, which is where the real errors are. */
  interface Matchers {
    toBe(expected: unknown): void;
    toEqual(expected: unknown): void;
    toContain(expected: unknown): void;
    toBeGreaterThan(expected: number | bigint): void;
    toBeGreaterThanOrEqual(expected: number | bigint): void;
    toBeLessThanOrEqual(expected: number | bigint): void;
    toBeNull(): void;
    /** `tests/admin-routes.test.ts`: a field the BFF declines to forward is *absent* from the
     *  outbound body, which is a different assertion from it being present and null. */
    toBeUndefined(): void;
    /** `tests/evaluation-baselines.test.ts`: a named prose section of a baseline file was found
     *  at all. A `.find()` returning `undefined` there means the parser lost the section that
     *  carries the no-threshold reasoning, which is the defect those tests exist to catch. */
    toBeDefined(): void;
    toThrow(expected?: string | RegExp | Error): void;
    toMatch(expected: string | RegExp): void;
    toHaveLength(expected: number): void;
    /** Inverts the matcher that follows. */
    readonly not: Matchers;
  }

  /** `label` is bun's optional assertion message, used by `tests/boundaries.test.ts`. */
  export function expect(actual: unknown, label?: string): Matchers;

  export function describe(label: string, body: () => void): void;
  export function test(label: string, body: () => void | Promise<void>): void;
  /** The design-system gates moved in from the package, where they were written for vitest. */
  export function it(label: string, body: () => void | Promise<void>): void;
  export function beforeEach(body: () => void | Promise<void>): void;
  export function afterEach(body: () => void | Promise<void>): void;
}

/** Globals from the bun runtime, used by `tests/boundaries.test.ts` to walk the source tree. */
declare namespace Bun {
  class Glob {
    constructor(pattern: string);
    scan(options: { readonly cwd: string }): AsyncIterable<string>;
  }
  function fileURLToPath(url: URL | string): string;
}
