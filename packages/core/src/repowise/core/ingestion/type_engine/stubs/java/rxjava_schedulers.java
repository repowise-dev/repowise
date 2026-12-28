package io.reactivex.rxjava3.schedulers;

import io.reactivex.rxjava3.core.Scheduler;

public final class Schedulers {
  public static Scheduler io();
  public static Scheduler computation();
  public static Scheduler newThread();
  public static Scheduler single();
  public static Scheduler trampoline();
}
