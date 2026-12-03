import type { ReactNode } from "react";

/** Text for assistive technology only. Used wherever colour or shape carries
 *  meaning visually and the same meaning must exist as words. */
export function VisuallyHidden({ children }: { readonly children: ReactNode }) {
  return <span className="dga-visually-hidden">{children}</span>;
}
