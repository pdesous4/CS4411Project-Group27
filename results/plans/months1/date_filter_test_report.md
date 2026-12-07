# Experiment E6 Notes

Want to know two things: does a narrower date filter make a superset chart's query faster, and is postgreSQL's index the reason?

File structure:

|                 | PostgreSQL                                          | ClickHouse                                |
|-----------------|-----------------------------------------------------|-------------------------------------------|
| File Structure: | Heap file: rows sit in pages in no particular order | Column store: each column in its own fole |
| Index on date   | B+ tree                                             | Sparse primary index on sort key          |

In a heap file, finding one day of trips without an index means reading the whole table. A B+ tree keeps the dates sorted, so PostgreSQL fetches only those rows. It's a secondary (unclustered) index, because the heap itself isn't sorted by date. ClickHouse is closer to a clustered design, since the data is physically stored in date order.

## Results

Median time in milliseconds, 1 month of data (the later of the two runs; the earlier one matched within about 10 ms).

| **Range** | **Backend** | **Superset (ms)** | **Direct (ms)** | **Overhead (ms)** | **Indexes off (ms)** |
|-----------|-------------|-------------------|-----------------|-------------------|----------------------|
| 1 day     | PostgreSQL  | 71                | 19              | 52                | 366                  |
| 1 week    | PostgreSQL  | 186               | 123             | 63                | 460                  |
| All data  | PostgreSQL  | 379               | 324             | 55                | 363                  |
| 1 day     | ClickHouse  | 60                | 5               | 55                | n/a                  |
| 1 week    | ClickHouse  | 59                | 6               | 53                | n/a                  |
| All data  | ClickHouse  | 63                | 9               | 54                | n/a                  |

## What we found

**The index pays off when the filter is selective.** One day is only about 3% of January's rows, and with the index PostgreSQL answered in 19 ms instead of 366 ms, about 19 times faster. One week is about 23% of the rows, and the gap shrank to about 3.7 times (123 ms against 460 ms). With no filter, the index made no difference (324 ms against 363 ms), because every row is needed anyway. This is the usual access-path trade-off from query evaluation: the more rows a filter keeps, the less an index helps, and a sequential scan eventually wins.

**ClickHouse was fast at every range.** It took 5 to 9 ms direct. That fits its design: data sorted by date, a sparse index that skips blocks, and reading only the columns the query needs. We didn't measure rows read, so this is an explanation, not something we proved.

**Superset's overhead stayed flat.**
