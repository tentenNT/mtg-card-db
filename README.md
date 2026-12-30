# mtg-card-db

近年のスタンダードを網羅したカードDBと、その構築・検索・デッキ集計の道具。
仕様は [SPEC.md](SPEC.md) を参照。

データ出典: [Scryfall](https://scryfall.com/) と
[Scryfall Tagger](https://tagger.scryfall.com/)。
DB本体は派生データのためリポジトリに含めない。

## 使い方

```sh
# DB構築（Scryfallから取得。Tagger bulkは任意）
python3 src/build.py --db cards.sqlite3 --tagger oracle-tags.jsonl.gz

# 検索
python3 src/query.py --db cards.sqlite3 --name ラノワール
python3 src/query.py --db cards.sqlite3 --color G --type Creature --cmc 1
python3 src/query.py --db cards.sqlite3 --tag ramp --legal-on 2027-02-03

# デッキ集計（アリーナ形式）
python3 src/deck.py --db cards.sqlite3 deck.txt
```

## テスト

```sh
python3 -m unittest discover -s tests
```
