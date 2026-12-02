import { forwardRef, type InputHTMLAttributes } from "react";
import { cn } from "@/lib/utils";

export const Input = forwardRef<HTMLInputElement, InputHTMLAttributes<HTMLInputElement>>(({ className, ...props }, ref) => (
  <input ref={ref} className={cn("h-10 w-full rounded-[10px] border border-line-strong bg-panel px-3 text-[15px] text-ink " +
    "placeholder:text-faint outline-none focus:border-accent/60 focus:ring-3 focus:ring-accent/12", className)} {...props} />
));
Input.displayName = "Input";
