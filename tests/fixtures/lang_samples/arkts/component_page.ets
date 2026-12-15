import { promptAction } from '@kit.ArkUI';
import { formatLabel } from './Format';

export interface CardItem {
  id: number;
  title: string;
}

@Styles function cardStyle() {
  .width('100%')
  .padding(8)
}

@Extend(Text) function titleText(size: number) {
  .fontSize(size)
  .fontWeight(FontWeight.Bold)
}

@Builder
export function badge(label: string) {
  Text(label).titleText(12)
}

@Component
export struct ItemCard {
  @Prop item: CardItem = { id: 0, title: '' };
  @State pressed: boolean = false;

  aboutToAppear(): void {
    this.pressed = false;
  }

  @Builder
  header() {
    Row() {
      Text(formatLabel(this.item.title)).titleText(16)
      badge(String(this.item.id))
    }
  }

  build() {
    Column({ space: 8 }) {
      this.header()
      Button('open').onClick(() => {
        this.pressed = !this.pressed;
        promptAction.showToast({ message: this.item.title });
      })
    }.cardStyle()
  }
}

@Entry
@Component
struct ListPage {
  @State items: CardItem[] = [];

  private count(min: number): number {
    let total = 0;
    for (const it of this.items) {
      if (it.id > min) {
        total++;
      }
    }
    return total;
  }

  build() {
    List() {
      ForEach(this.items, (it: CardItem) => {
        ListItem() {
          ItemCard({ item: it })
        }
      }, (it: CardItem) => it.id.toString())
    }
    .height('100%')
  }
}
