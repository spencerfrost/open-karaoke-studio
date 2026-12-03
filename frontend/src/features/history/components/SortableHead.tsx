import { ArrowDown, ArrowUp, ArrowUpDown } from "lucide-react";
import { TableHead } from "@/components/ui/table";
import { cn } from "@/lib/utils";

export interface SortState<K extends string> {
  key: K;
  direction: "asc" | "desc";
}

interface SortableHeadProps<K extends string> {
  column: K;
  label: string;
  sort: SortState<K>;
  onSort: (next: SortState<K>) => void;
  /** Direction on the first click: numbers and dates read best biggest first. */
  firstDirection?: "asc" | "desc";
  className?: string;
}

/** A column header that sorts the table: click once to sort, again to flip. */
function SortableHead<K extends string>({
  column,
  label,
  sort,
  onSort,
  firstDirection = "asc",
  className,
}: SortableHeadProps<K>) {
  const active = sort.key === column;
  const Icon = !active
    ? ArrowUpDown
    : sort.direction === "asc"
      ? ArrowUp
      : ArrowDown;

  return (
    <TableHead
      className={className}
      aria-sort={
        active
          ? sort.direction === "asc"
            ? "ascending"
            : "descending"
          : undefined
      }
    >
      <button
        type="button"
        className={cn(
          "inline-flex items-center gap-1 hover:text-foreground",
          active ? "text-foreground" : "text-foreground-dim",
        )}
        onClick={() =>
          onSort({
            key: column,
            direction: active
              ? sort.direction === "asc"
                ? "desc"
                : "asc"
              : firstDirection,
          })
        }
      >
        {label}
        <Icon className="size-3.5 opacity-70" />
      </button>
    </TableHead>
  );
}

export default SortableHead;
