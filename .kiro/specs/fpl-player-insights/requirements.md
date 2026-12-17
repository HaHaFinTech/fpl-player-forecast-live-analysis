# Requirements Document

## Introduction

FPL Player Insights is a web application that lets users explore the latest Fantasy Premier League (FPL) player statistics and get AI-generated performance predictions. The source data is `fpl_player_statistics.csv`, which is periodically replaced with a fresh extract.

Each CSV file is a snapshot: one row per player with cumulative season totals (e.g. `total_points`, `minutes`, `goals_scored`, `expected_goals`), the latest gameweek's points (`event_points`) and an `extracted_at` timestamp. The CSV has no gameweek column. So the application builds weekly history by keeping every imported snapshot and mapping each one to a gameweek. The current file (extracted 2026-09-28) covers gameweeks 1–5 of the season.

Users can search for players by name and view their performance by gameweek, overall (season totals) and as averages. They can also pick players and ask for AI predictions of likely performance over the next few gameweeks (short term) and months (long term).

## Glossary

- **Application**: The FPL Player Insights system as a whole, including the UI, backend and data store.
- **UI**: The browser-based user interface of the Application.
- **Dataset_File**: The `fpl_player_statistics.csv` file, containing one header row and one row per player, with columns including `player_id`, `first_name`, `second_name`, `player_name`, `club_name`, `position_name`, `extracted_at`, `total_points`, `event_points`, `now_cost`, `selected_by_percent`, `minutes`, `goals_scored`, `assists`, `clean_sheets`, `goals_conceded`, `bonus`, `bps`, `ict_index`, `form`, `points_per_game`, `expected_goals`, `expected_assists`, `expected_goal_involvements`, `starts` and `news`.
- **CSV_Parser**: The component that turns a Dataset_File into Player_Records.
- **CSV_Printer**: The component that turns Player_Records back into Dataset_File format.
- **Player_Record**: One player's data from a single Dataset_File row, keyed by `player_id`.
- **Snapshot**: The complete set of Player_Records imported from one Dataset_File, identified by its `extracted_at` timestamp.
- **Gameweek**: One numbered FPL round (1–38) of the Premier League season.
- **Data_Importer**: The component that detects, validates and stores new Dataset_File versions as Snapshots.
- **Snapshot_Store**: The persistent storage holding all imported Snapshots.
- **Stats_Engine**: The component that works out weekly, overall and average statistics from the Snapshot_Store.
- **Weekly_Stats**: A player's statistics for one Gameweek, taken as the difference between that Gameweek's cumulative values and the previous Gameweek's cumulative values, with points taken from `event_points`.
- **Overall_Stats**: A player's cumulative season totals from the latest Snapshot.
- **Average_Stats**: A player's Overall_Stats divided by the number of Gameweeks the player has appeared in (Gameweeks with `minutes` greater than 0).
- **Player_Search**: The UI component for finding players by name.
- **Prediction_Engine**: The AI component that forecasts a player's future performance.
- **Prediction**: The Prediction_Engine's output for one player: predicted points per future Gameweek plus a total over the chosen horizon.
- **Prediction_Horizon**: The number of future Gameweeks covered by a Prediction: short term (1–6 Gameweeks) or long term (7–20 Gameweeks, about 2 to 5 months).
- **Comparison_List**: The set of players a user has selected for prediction.

## Requirements

### Requirement 1: Parse the Dataset File

**User Story:** As a developer, I want the Dataset_File parsed reliably, so that the Application works with correct player data.

#### Acceptance Criteria

1. WHEN a valid Dataset_File is provided, THE CSV_Parser SHALL produce one Player_Record for each data row.
2. THE CSV_Parser SHALL map columns by header name, not by column position.
3. THE CSV_Parser SHALL keep UTF-8 characters in player names (e.g. "Groß", "Ødegaard", "Vušković") exactly as written.
4. WHEN a numeric column contains an empty value, THE CSV_Parser SHALL store that field as null.
5. IF a Dataset_File is missing any of the columns `player_id`, `player_name`, `club_name`, `position_name`, `extracted_at`, `total_points`, `event_points` or `minutes`, THEN THE CSV_Parser SHALL reject the file with an error naming the missing columns.
6. IF a data row has a non-numeric value in a numeric column, THEN THE CSV_Parser SHALL reject that row with an error giving the row number and column name.
7. THE CSV_Printer SHALL format Player_Records as a valid Dataset_File with the same header columns.
8. FOR ALL valid sets of Player_Records, printing with the CSV_Printer and then parsing with the CSV_Parser SHALL produce an equivalent set of Player_Records (round-trip property).

### Requirement 2: Import Dataset Updates

**User Story:** As a user, I want the Application to pick up the latest dataset automatically, so that I always see current statistics.

#### Acceptance Criteria

1. WHEN the Dataset_File is replaced with a version that has a new `extracted_at` value, THE Data_Importer SHALL import the file as a new Snapshot within 5 minutes.
2. WHEN a new Snapshot is imported, THE Data_Importer SHALL assign the Snapshot a Gameweek number.
3. WHEN a Dataset_File has an `extracted_at` value that already exists in the Snapshot_Store, THE Data_Importer SHALL keep the stored Snapshot unchanged (idempotent import).
4. IF a Dataset_File fails validation, THEN THE Data_Importer SHALL keep the previously stored Snapshots unchanged and log the validation error.
5. WHEN a new Snapshot is imported for a Gameweek that already has a Snapshot, THE Data_Importer SHALL replace the Gameweek's earlier Snapshot with the newer one.
6. THE Snapshot_Store SHALL keep every imported Snapshot for the current season.

### Requirement 3: Show Dataset Freshness

**User Story:** As a user, I want to know how current the data is, so that I can trust what I am viewing.

#### Acceptance Criteria

1. THE UI SHALL show the `extracted_at` timestamp of the latest Snapshot in the user's local time zone.
2. THE UI SHALL show the latest Gameweek number in the Snapshot_Store.
3. WHEN a new Snapshot is imported while a user has the UI open, THE UI SHALL tell the user that updated data is available.

### Requirement 4: Search and Select Players by Name

**User Story:** As a user, I want to find players by name, so that I can quickly view the players I care about.

#### Acceptance Criteria

1. WHEN a user types 2 or more characters into the Player_Search, THE Player_Search SHALL list players whose `player_name`, `first_name` or `second_name` contains the typed text, within 300 milliseconds.
2. THE Player_Search SHALL match names regardless of letter case and accents (e.g. "odegaard" matches "Ødegaard").
3. THE Player_Search SHALL show each result's `player_name`, `club_name`, `position_name` and `now_cost`.
4. WHERE club or position filters are selected, THE Player_Search SHALL list only players matching the selected `club_name` and `position_name` values.
5. WHEN a user selects a player from the Player_Search results, THE UI SHALL open that player's performance view.
6. IF no players match the typed text, THEN THE Player_Search SHALL show a "no players found" message.

### Requirement 5: View Weekly Performance

**User Story:** As a user, I want to see a player's performance for each gameweek, so that I can follow trends over the season.

#### Acceptance Criteria

1. WHEN a user opens a player's performance view, THE UI SHALL show the player's Weekly_Stats for every Gameweek in the Snapshot_Store, both as a table and as a points-per-Gameweek chart.
2. THE Stats_Engine SHALL compute Weekly_Stats for points, minutes, goals scored, assists, clean sheets, bonus, expected goals and expected assists.
3. FOR ALL players, the sum of the player's Weekly_Stats points across all Gameweeks SHALL equal the `total_points` value in the latest Snapshot (invariant).
4. IF a player has no Player_Record in a Gameweek's Snapshot, THEN THE UI SHALL mark that Gameweek as "no data" for the player.
5. THE UI SHALL provide a text alternative for the chart that lists each Gameweek's points value.

### Requirement 6: View Overall and Average Performance

**User Story:** As a user, I want to see season totals and averages for a player, so that I can judge overall value.

#### Acceptance Criteria

1. WHEN a user opens a player's performance view, THE UI SHALL show the player's Overall_Stats for `total_points`, `minutes`, `goals_scored`, `assists`, `clean_sheets`, `bonus`, `expected_goals`, `expected_assists`, `form`, `now_cost` and `selected_by_percent`.
2. WHEN a user opens a player's performance view, THE UI SHALL show the player's Average_Stats for points, minutes, goals scored, assists and bonus, rounded to 2 decimal places.
3. IF a player has 0 Gameweeks with `minutes` greater than 0, THEN THE Stats_Engine SHALL show Average_Stats as "not available".
4. WHEN a player's latest Player_Record has a non-empty `news` value, THE UI SHALL show the `news` text on the player's performance view.

### Requirement 7: Select Players for Prediction

**User Story:** As a user, I want to pick specific players for AI prediction, so that I can compare their likely future output.

#### Acceptance Criteria

1. WHEN a user adds a player to the Comparison_List, THE UI SHALL show the player in the Comparison_List.
2. THE Comparison_List SHALL hold between 1 and 5 players.
3. IF a user tries to add a sixth player to the Comparison_List, THEN THE UI SHALL block the addition and show a message stating the 5-player limit.
4. WHEN a user adds a player who is already in the Comparison_List, THE UI SHALL leave the Comparison_List unchanged.
5. WHEN a user removes a player from the Comparison_List, THE UI SHALL remove the player from the Comparison_List.

### Requirement 8: Generate AI Performance Predictions

**User Story:** As a user, I want AI predictions of how my chosen players will perform in the coming weeks and months, so that I can plan transfers.

#### Acceptance Criteria

1. WHEN a user requests a Prediction with a chosen Prediction_Horizon, THE Prediction_Engine SHALL return a Prediction for each player in the Comparison_List within 10 seconds.
2. THE Prediction SHALL include predicted points for each Gameweek in the Prediction_Horizon and the total predicted points across the Prediction_Horizon.
3. FOR ALL Predictions, the total predicted points SHALL equal the sum of the per-Gameweek predicted points (invariant).
4. FOR ALL Predictions, each per-Gameweek predicted points value SHALL be greater than or equal to 0.
5. THE Prediction SHALL include a lower and an upper bound for each per-Gameweek value, with the lower bound less than or equal to the predicted value and the predicted value less than or equal to the upper bound.
6. THE Prediction_Engine SHALL base each Prediction on the player's Weekly_Stats, Overall_Stats, `form`, `expected_goal_involvements`, `starts` and `news` values from the Snapshot_Store.
7. WHEN the Prediction_Engine is given the same Snapshot_Store contents and the same inputs, THE Prediction_Engine SHALL return the same Prediction (deterministic output).
8. WHILE a player has Weekly_Stats for fewer than 3 Gameweeks, THE UI SHALL show a low-confidence notice alongside that player's Prediction.
9. IF the Prediction_Engine fails to produce a Prediction, THEN THE UI SHALL show an error message and keep the Comparison_List unchanged.

### Requirement 9: Display Predictions

**User Story:** As a user, I want predictions shown clearly next to each other, so that I can compare players at a glance.

#### Acceptance Criteria

1. WHEN Predictions are returned, THE UI SHALL show every player in the Comparison_List side by side with per-Gameweek predicted points, bounds and total.
2. THE UI SHALL show the `extracted_at` timestamp of the Snapshot each Prediction was based on.
3. THE UI SHALL show a notice that Predictions are estimates and do not guarantee real outcomes.
4. WHEN a new Snapshot is imported after a Prediction was generated, THE UI SHALL mark that Prediction as out of date.

### Requirement 10: Accessibility

**User Story:** As a user with accessibility needs, I want to use every feature with assistive technology, so that I can use the Application fully.

#### Acceptance Criteria

1. THE UI SHALL make every interactive control reachable and usable with the keyboard alone.
2. THE UI SHALL give every interactive control an accessible name.
3. THE UI SHALL meet a text contrast ratio of at least 4.5:1 against the background.
