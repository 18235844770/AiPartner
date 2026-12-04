const fiveMinutes = 5 * 60 * 1000;
const timeFormat = new Intl.DateTimeFormat("zh-CN", {
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});
const dateFormat = new Intl.DateTimeFormat("zh-CN", {
  year: "numeric",
  month: "long",
  day: "numeric",
});

export function messageTimeLabel(
  current: string,
  previous: string | undefined,
  now = new Date(),
): string {
  const date = new Date(current);
  if (Number.isNaN(date.getTime())) return "";
  if (previous && date.getTime() - Date.parse(previous) < fiveMinutes) return "";

  const time = timeFormat.format(date);
  const day = dateFormat.format(date);
  return day === dateFormat.format(now) ? time : `${day} ${time}`;
}
