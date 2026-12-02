import { cva, type VariantProps } from "class-variance-authority";
import { forwardRef, type ButtonHTMLAttributes } from "react";
import { cn } from "@/lib/utils";

export const buttonVariants = cva(
  "inline-flex items-center justify-center gap-1.5 whitespace-nowrap rounded-[10px] text-sm font-medium transition-colors " +
    "disabled:pointer-events-none disabled:opacity-45 focus-visible:outline-2 focus-visible:outline-accent/50 [&_svg]:size-4 [&_svg]:shrink-0",
  {
    variants: {
      variant: {
        default: "bg-ink text-white hover:bg-ink/88",
        accent: "bg-accent text-white hover:bg-accent-ink",
        outline: "border border-line-strong bg-panel text-ink hover:bg-sidebar",
        ghost: "text-ink-2 hover:bg-black/[0.05] hover:text-ink",
        soft: "bg-accent-soft text-accent-ink hover:bg-[#E2E5FB]",
      },
      size: { sm: "h-8 px-3", md: "h-9 px-3.5", lg: "h-11 px-5 text-[15px]", icon: "size-9", "icon-sm": "size-8" },
    },
    defaultVariants: { variant: "default", size: "md" },
  },
);

export type ButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & VariantProps<typeof buttonVariants>;

export const Button = forwardRef<HTMLButtonElement, ButtonProps>(({ className, variant, size, ...props }, ref) => (
  <button ref={ref} className={cn(buttonVariants({ variant, size }), className)} {...props} />
));
Button.displayName = "Button";
