PRAGMA foreign_keys=OFF;
BEGIN TRANSACTION;
CREATE TABLE _sqlx_migrations (
    version BIGINT PRIMARY KEY,
    description TEXT NOT NULL,
    installed_on TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    success BOOLEAN NOT NULL,
    checksum BLOB NOT NULL,
    execution_time BIGINT NOT NULL
);
INSERT INTO _sqlx_migrations VALUES(1,'3.0.0','2026-11-19 00:17:48',1,X'f67876d797c7c8ea81610dde383d657903000dc3783f22faf1945b131be8ab8389a5509cdfa265546cc6e30d64496e66',3403578);
CREATE TABLE Hentai
(
    id INTEGER NOT NULL,
    cover_type TEXT NOT NULL,
    media_id INTEGER NOT NULL,
    num_favorites INTEGER NOT NULL,
    num_pages INTEGER NOT NULL,
    page_types TEXT NOT NULL,
    scanlator TEXT,
    title_english TEXT,
    title_japanese TEXT,
    title_pretty TEXT,
    upload_date TEXT NOT NULL,
    PRIMARY KEY(id)
);
INSERT INTO Hentai VALUES(300000,'j',1563073,1463,8,'jjjjjjjj',NULL,'(C97) [bolze. (Maru Mikan)] Shousho no Shoujo to Himitsu no Oshigoto (Ryza no Atelier)','(C97) [bolze. (○蜜柑)] 床初の少女と秘密のお仕事 (ライザのアトリエ)','Shousho no Shoujo to Himitsu no Oshigoto','2020-02-02T05:30:21+00:00');
INSERT INTO Hentai VALUES(500000,'j',2850999,3897,19,'jjjjjjjjjjjjjjjjjjj',NULL,'(C102) [Clochette (Sakura Yuki)] Konpou Shoujo Yuuka - Packaging Girl Series -  Yuuka (Blue Archive)','(C102) [Clochette (咲良ゆき)] 梱包少女ユウカ (ブルーアーカイブ)','Konpou Shoujo Yuuka - Packaging Girl Series -  Yuuka','2024-03-08T10:06:28+00:00');
INSERT INTO Hentai VALUES(698330,'w',4338039,67,33,'wwwwwwwwwwwwwwwwwwwwwwwwwwwwwwwww',NULL,'[Nabochi] Ane ni Natta Ani ga Yuuwaku Shite kita node - 变成姐姐的哥哥来诱惑我了 [Chinese]','[ナボチ] 姉になった兄が誘惑してきたので [中国翻訳]','Ane ni Natta Ani ga Yuuwaku Shite kita node - 变成姐姐的哥哥来诱惑我了','2026-11-18T18:05:52+00:00');
CREATE TABLE Tag
(
    id INTEGER NOT NULL,
    name TEXT NOT NULL,
    type TEXT NOT NULL,
    url TEXT NOT NULL,
    PRIMARY KEY(id)
);
INSERT INTO Tag VALUES(763,'maru mikan','artist','/artist/maru-mikan/');
INSERT INTO Tag VALUES(2937,'big breasts','tag','/tag/big-breasts/');
INSERT INTO Tag VALUES(6346,'japanese','language','/language/japanese/');
INSERT INTO Tag VALUES(8653,'netorare','tag','/tag/netorare/');
INSERT INTO Tag VALUES(13720,'nakadashi','tag','/tag/nakadashi/');
INSERT INTO Tag VALUES(13989,'ahegao','tag','/tag/ahegao/');
INSERT INTO Tag VALUES(17249,'translated','language','/language/translated/');
INSERT INTO Tag VALUES(22079,'drugs','tag','/tag/drugs/');
INSERT INTO Tag VALUES(23965,'chloroform','tag','/tag/chloroform/');
INSERT INTO Tag VALUES(24201,'stockings','tag','/tag/stockings/');
INSERT INTO Tag VALUES(27473,'mosaic censorship','tag','/tag/mosaic-censorship/');
INSERT INTO Tag VALUES(27998,'clochette','group','/group/clochette/');
INSERT INTO Tag VALUES(28869,'stuck in wall','tag','/tag/stuck-in-wall/');
INSERT INTO Tag VALUES(29963,'chinese','language','/language/chinese/');
INSERT INTO Tag VALUES(32811,'bolze.','group','/group/bolze/');
INSERT INTO Tag VALUES(33172,'doujinshi','category','/category/doujinshi/');
INSERT INTO Tag VALUES(35762,'sole female','tag','/tag/sole-female/');
INSERT INTO Tag VALUES(69621,'sakura yuki','artist','/artist/sakura-yuki/');
INSERT INTO Tag VALUES(85295,'twintails','tag','/tag/twintails/');
INSERT INTO Tag VALUES(90671,'original','parody','/parody/original/');
INSERT INTO Tag VALUES(109749,'reisalin stout','character','/character/reisalin-stout/');
INSERT INTO Tag VALUES(113191,'atelier ryza','parody','/parody/atelier-ryza/');
INSERT INTO Tag VALUES(128408,'blue archive','parody','/parody/blue-archive/');
INSERT INTO Tag VALUES(134366,'yuuka hayase','character','/character/yuuka-hayase/');
INSERT INTO Tag VALUES(138200,'gender change','tag','/tag/gender-change/');
INSERT INTO Tag VALUES(138277,'rough translation','tag','/tag/rough-translation/');
INSERT INTO Tag VALUES(148500,'halo','tag','/tag/halo/');
INSERT INTO Tag VALUES(157208,'nabochi','artist','/artist/nabochi/');
CREATE TABLE Hentai_Tag
(
    hentai_id INTEGER NOT NULL,
    tag_id INTEGER NOT NULL,
    PRIMARY KEY(hentai_id, tag_id),
    FOREIGN KEY(hentai_id) REFERENCES Hentai(id),
    FOREIGN KEY(tag_id) REFERENCES Tag(id)
);
INSERT INTO Hentai_Tag VALUES(300000,33172);
INSERT INTO Hentai_Tag VALUES(300000,6346);
INSERT INTO Hentai_Tag VALUES(300000,2937);
INSERT INTO Hentai_Tag VALUES(300000,35762);
INSERT INTO Hentai_Tag VALUES(300000,13720);
INSERT INTO Hentai_Tag VALUES(300000,24201);
INSERT INTO Hentai_Tag VALUES(300000,13989);
INSERT INTO Hentai_Tag VALUES(300000,8653);
INSERT INTO Hentai_Tag VALUES(300000,22079);
INSERT INTO Hentai_Tag VALUES(300000,32811);
INSERT INTO Hentai_Tag VALUES(300000,113191);
INSERT INTO Hentai_Tag VALUES(300000,109749);
INSERT INTO Hentai_Tag VALUES(300000,763);
INSERT INTO Hentai_Tag VALUES(500000,33172);
INSERT INTO Hentai_Tag VALUES(500000,6346);
INSERT INTO Hentai_Tag VALUES(500000,13720);
INSERT INTO Hentai_Tag VALUES(500000,85295);
INSERT INTO Hentai_Tag VALUES(500000,128408);
INSERT INTO Hentai_Tag VALUES(500000,148500);
INSERT INTO Hentai_Tag VALUES(500000,23965);
INSERT INTO Hentai_Tag VALUES(500000,28869);
INSERT INTO Hentai_Tag VALUES(500000,134366);
INSERT INTO Hentai_Tag VALUES(500000,27998);
INSERT INTO Hentai_Tag VALUES(500000,69621);
INSERT INTO Hentai_Tag VALUES(698330,33172);
INSERT INTO Hentai_Tag VALUES(698330,17249);
INSERT INTO Hentai_Tag VALUES(698330,2937);
INSERT INTO Hentai_Tag VALUES(698330,29963);
INSERT INTO Hentai_Tag VALUES(698330,90671);
INSERT INTO Hentai_Tag VALUES(698330,13720);
INSERT INTO Hentai_Tag VALUES(698330,27473);
INSERT INTO Hentai_Tag VALUES(698330,138277);
INSERT INTO Hentai_Tag VALUES(698330,138200);
INSERT INTO Hentai_Tag VALUES(698330,157208);
COMMIT;
