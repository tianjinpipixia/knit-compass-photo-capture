# 新着順でのブランド巡回

登録済み65ブランドを対象に、公式新着順を最優先する。新着順を確認できないブランドは既存入口での観測を継続し、並び順未確認と記録する。掲載順と発売日は別の情報として扱う。

- BAYCREW’Sの5ブランドは婦人ニット／セーターとカーディガンを対象にする。指定のIENAアウトレット入口は別に保持する。同一品番が両方に出た日の主記録は通常側とし、取得元は両方記録する。
- 設定済み58ブランド。MUJI、MUJI Labo、coen、NATURAL BEAUTY BASIC、SENSE OF PLACE、green label relaxing、ZARAは未確認。設定数と当日の実取得数は区別する。

## M1 Proへの反映

既存の起動スクリプトは観測時にレビュー済みGitHub mainを取得する。起動スクリプトやLaunchAgent、定時刻は変更しない。次の05:30（JST）の定時実行でレシートの source_sha と observations/latest.json の newest_order、06:40（JST）の監視結果、Owner検索への反映を照合する。すでに当日分がある場合は同日を再公開しない。
