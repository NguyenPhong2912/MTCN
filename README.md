# Air Quality HCM

Flask website về chất lượng không khí TP.HCM, có API AQICN, hiệu ứng 3D, video nền và các tầng nội dung.

## Deploy Vercel

Set các biến môi trường trong Vercel:

- `AQICN_TOKEN`
- `AQICN_FEED=@8767`
- `AQICN_FALLBACK_FEEDS=ho chi minh,hcmc,saigon`
- `AQICN_REQUIRE_HCM=1`
- `FLASK_SECRET_KEY`

