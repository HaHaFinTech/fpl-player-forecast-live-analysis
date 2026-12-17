// Comparison_List logic (Requirement 7). Pure functions, no DOM access.
// Players are identified by their `player_id`. Inputs are never mutated.

/** Maximum number of players in the Comparison_List (Req 7.2). */
export const MAX = 5;

/** Message the UI announces when a sixth player is added (Req 7.3). */
export const LIMIT_MESSAGE = `You can compare up to ${MAX} players.`;

/**
 * @typedef {{ player_id: number }} Player
 * @typedef {{ code: "limit", message: string }} ComparisonError
 * @typedef {{ list: Player[], error?: ComparisonError }} AddResult
 */

function assertList(list) {
  if (!Array.isArray(list)) {
    throw new TypeError("list must be an array");
  }
}

/**
 * Add a player to the list.
 *
 * - Player already present (same player_id): returns `{ list }` with the input
 *   reference unchanged and no error (Req 7.4).
 * - List already holds MAX players: returns `{ list, error: { code: "limit",
 *   message: LIMIT_MESSAGE } }` with the input reference unchanged (Req 7.3).
 * - Otherwise: returns `{ list: [...list, player] }`, a new array (Req 7.1).
 *
 * @param {Player[]} list
 * @param {Player} player
 * @returns {AddResult}
 * @throws {TypeError} if `list` is not an array or `player` has no player_id.
 */
export function add(list, player) {
  assertList(list);
  if (player == null || player.player_id === undefined || player.player_id === null) {
    throw new TypeError("player must have a player_id");
  }
  if (list.some((p) => p.player_id === player.player_id)) {
    return { list };
  }
  if (list.length >= MAX) {
    return { list, error: { code: "limit", message: LIMIT_MESSAGE } };
  }
  return { list: [...list, player] };
}

/**
 * Remove the player with `id` from the list (Req 7.5). Always returns a new
 * array; its content equals the input when no player has that id.
 *
 * @param {Player[]} list
 * @param {number} id
 * @returns {Player[]}
 * @throws {TypeError} if `list` is not an array.
 */
export function remove(list, id) {
  assertList(list);
  return list.filter((p) => p.player_id !== id);
}
