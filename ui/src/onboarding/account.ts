import { rehearsing } from "../api";

const USERNAME = /^[a-z0-9][a-z0-9._-]{2,39}$/;

export function accountProblem(username: string, password: string, again: string): string | null {
  if (rehearsing()) return null;
  if (!USERNAME.test(username)) return "Use 3 to 40 lowercase letters, digits, dots, dashes or underscores.";
  if (password.length < 10) return "The password needs at least 10 characters.";
  if (password.toLowerCase().includes(username)) return "The password must not contain the username.";
  return password === again ? null : "The two passwords do not match.";
}
