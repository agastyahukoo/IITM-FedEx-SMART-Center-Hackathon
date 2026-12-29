import * as Progress from "@radix-ui/react-progress";

export function ProgressBar({ percent, label }: { percent: number; label: string }) {
  const value = Math.max(0, Math.min(100, percent));
  return (
    <Progress.Root className="bar" value={value} aria-label={label}>
      <Progress.Indicator style={{ transform: `translateX(-${100 - value}%)` }} />
    </Progress.Root>
  );
}
