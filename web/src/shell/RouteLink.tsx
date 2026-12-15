import type { AnchorHTMLAttributes, MouseEvent } from "react";
import { hrefFor, type Route } from "../lib/route";

type Props = Omit<AnchorHTMLAttributes<HTMLAnchorElement>, "href"> & {
  route: Route;
  /** The shell's `navigate`: a change of view the app makes moves focus to the new view's title. */
  onNavigate: (to: Route) => void;
};

/**
 * A real link to a view (it opens in a new tab, and its address can be copied), whose plain click
 * changes the view through the app instead of the address bar.
 */
export function RouteLink({ route, onNavigate, onClick, ...rest }: Props) {
  const href = hrefFor(route);
  const follow = (e: MouseEvent<HTMLAnchorElement>) => {
    onClick?.(e);
    if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    if (location.hash !== href) onNavigate(route);
  };
  return <a {...rest} href={href} onClick={follow} />;
}
