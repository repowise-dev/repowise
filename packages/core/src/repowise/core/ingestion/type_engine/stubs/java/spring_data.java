package org.springframework.data.domain;

import java.io.Serializable;
import java.util.List;
import java.util.Optional;
import java.util.function.Function;
import org.springframework.data.util.Streamable;

public interface Slice<T> extends Streamable<T> {
  int getNumber();
  int getSize();
  int getNumberOfElements();
  List<T> getContent();
  boolean hasContent();
  Sort getSort();
  boolean isFirst();
  boolean isLast();
  boolean hasNext();
  boolean hasPrevious();
  Pageable getPageable();
  Pageable nextPageable();
  Pageable previousPageable();
  <U> Slice<U> map(Function<? super T, ? extends U> by);
  default Pageable nextOrLastPageable();
  default Pageable previousOrFirstPageable();
}
public interface Page<T> extends Slice<T> {
  static <T> Page<T> empty();
  static <T> Page<T> empty(Pageable pageable);
  int getTotalPages();
  long getTotalElements();
  <U> Page<U> map(Function<? super T, ? extends U> by);
}
public class SliceImpl<T> implements Slice<T>, Serializable {
  public SliceImpl(List<T> content, Pageable pageable, boolean more) {}
  public SliceImpl(List<T> content) {}
}
public class PageImpl<T> implements Page<T>, Serializable {
  public PageImpl(List<T> content, Pageable pageable, long total) {}
  public PageImpl(List<T> content) {}
  public <U> Page<U> map(Function<? super T, ? extends U> by);
}
public interface Pageable {
  static Pageable unpaged();
  static Pageable ofSize(int size);
  boolean isPaged();
  boolean isUnpaged();
  int getPageNumber();
  int getPageSize();
  long getOffset();
  Sort getSort();
  Sort getSortOr(Sort sort);
  Pageable next();
  Pageable previousOrFirst();
  Pageable first();
  Pageable withPage(int number);
  boolean hasPrevious();
  Optional<Pageable> toOptional();
}
public class PageRequest implements Pageable, Serializable {
  public static PageRequest of(int number, int size);
  public static PageRequest of(int number, int size, Sort sort);
  public static PageRequest of(int number, int size, Sort.Direction direction, String... properties);
  public static PageRequest ofSize(int size);
  public PageRequest withSort(Sort sort);
  public PageRequest withSort(Sort.Direction direction, String... properties);
  public PageRequest next();
  public PageRequest previous();
  public PageRequest first();
  public PageRequest withPage(int number);
}
public class Sort implements Streamable<Sort.Order>, Serializable {
  public static Sort by(String... properties);
  public static Sort by(List<Order> orders);
  public static Sort by(Order... orders);
  public static Sort by(Direction direction, String... properties);
  public static Sort unsorted();
  public Sort descending();
  public Sort ascending();
  public Sort and(Sort sort);
  public boolean isSorted();
  public boolean isUnsorted();
  public Order getOrderFor(String property);
  public enum Direction {
    ASC, DESC;
    public boolean isAscending();
    public static Direction fromString(String value);
  }
  public static class Order implements Serializable {
    public Order(Direction direction, String property) {}
    public static Order by(String property);
    public static Order asc(String property);
    public static Order desc(String property);
    public Direction getDirection();
    public String getProperty();
    public boolean isAscending();
  }
}
