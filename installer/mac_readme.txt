Drivepull 처음 열기

1. Drivepull 을 옆의 Applications(응용 프로그램) 폴더로 끌어다 놓으세요.
2. 응용 프로그램 폴더에서 Drivepull 을 한 번 여세요. "열 수 없음" 안내가 나오면 '완료'를 누르세요.
   (Apple 에 등록하지 않은 앱이라 처음 한 번만 나오는 안내예요)
3. 시스템 설정 > 개인정보 보호 및 보안 을 열고, 맨 아래쪽의 "그래도 열기"를 누르세요.

그다음부터는 그냥 열려요. 앱 안에서 업데이트할 때는 다시 묻지 않아요.

"그래도 열기"가 안 보이면 터미널에 아래 한 줄을 넣고 다시 열어 보세요.
xattr -dr com.apple.quarantine /Applications/Drivepull.app
