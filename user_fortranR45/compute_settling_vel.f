!                    *******************************
                     SUBROUTINE COMPUTE_SETTLING_VEL
!                    *******************************
!
     &(WCHU,U,V,TRAV1,TRAV2,TRAV3,S,MESH3D, IELM3,
     & NPOIN2,NPOIN3,NPLAN,MSK,MASKEL,UETCAR,TA,HN)
!
!***********************************************************************
! TELEMAC3D   V7P2                                  31/08/2016
!***********************************************************************
!
! Calcul de Ws selon la formulation de Le Hir et al. (2000) 
! (cf. Lajaunie-Salla) > option FLOC_TYPE2 = 3
! Attention, à adapter si le nombre de traceurs global est modifié
! (cf. ITRAC)! Indices ICOH1 et ICOH2 à renseigner.
! L'option FLOC_TYPE2 = 2 (Soulsby) a été modifiée dans soulsbyfloc3d.f
! mais ne fonctionne pas bien (abandon).
!
!***********************************************************************
!
!brief    COMPUTES THE SETTLING VELOCITY AS A FUNCTION
!+        OF TEMPERATURE, SALINITY AND CONCENTRATION OF
!+        SUSPENDED SEDIMENT.
!+        CREATED FROM ALREADY EXISTING SUBROUTINE : VITCHU
!
!history  C LE NORMANT (LNH)
!+        01/08/91
!+        V5P1
!+
!
!history  JACEK A. JANKOWSKI PINXIT
!+        **/03/99
!+
!+   FORTRAN95 VERSION
!
!history  N.DURAND (HRW), S.E.BOURBAN (HRW)
!+        13/07/2010
!+        V6P0
!+   Translation of French comments within the FORTRAN sources into
!+   English comments
!
!history  N.DURAND (HRW), S.E.BOURBAN (HRW)
!+        21/08/2010
!+        V6P0
!+   Creation of DOXYGEN tags for automated documentation and
!+   cross-referencing of the FORTRAN sources
!
!history  C. VILLARET & T. BENSON & D. KELLY (HR-WALLINGFORD)
!+        27/02/2014
!+        V7P0
!+   New developments in sediment merged on 25/02/2014.
!
!~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
!| IELM3          |-->| DISCRETISATION TYPE FOR 3D
!| HN             |-->| WATER DEPTH AT TIME N
!| MASKEL         |-->| MASKING OF ELEMENTS
!|                |   | =1. : NORMAL   =0. : MASKED ELEMENT
!| MESH3D         |<->| 3D MESH
!| MSK            |-->| IF YES, THERE IS MASKED ELEMENTS.
!| NPOIN2         |-->| NUMBER OF POINTS IN 2D
!| NPOIN3         |-->| NUMBER OF POINTS IN 3D
!| NPLAN          |-->| NUMBER OF PLANES IN THE 3D MESH OF PRISMS
!| S              |-->| VOID STRUCTURE
!| SOULSBYWC      |-->| SWITCH FOR SOULSBY FLOCCULATION FORMULA
!| TA             |-->| TRACER CONCENTRATION (LAST ONE, NTRAC, IS SED)
!| TOB            |-->| BED SHEAR STRESS (INCLUDES TURBULENCE DAMPING)
!| TRAV1          |<->| WORK ARRAY
!| TRAV2          |<->| WORK ARRAY
!| TRAV3          |<->| WORK ARRAY
!| TURBA          |-->| FLOCCULATION COEFFICIENT
!| TURBB          |-->| COEFFICIENT RELATIVE TO FLOC DESTRUCTION
!| U,V            |-->| VELOCITY COMPONENTS
!| UETCAR         |-->| SQUARE OF THE FRICTION VELOCITY
!| WCHU           |<--| SEDIMENT SETTLING VELOCITY (M/S)
!~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
!
      USE BIEF
!
      USE DECLARATIONS_SPECIAL
      USE DECLARATIONS_TELEMAC3D, ONLY: IND_SED,PRIVE,NTRAC
      USE DECLARATIONS_GAIA, ONLY:NSUSP_TEL,NUM_ISUSP_ICLA,
     &     FLOC,FLOC_TYPE,HINDER,HIND_TYPE,CGEL,CINI,TURBA,TURBB,
     &     XWC0,TYPE_SED
      USE INTERFACE_TELEMAC3D, EX_COMPUTE_SETTLING_VEL =>
     &                         COMPUTE_SETTLING_VEL
      IMPLICIT NONE
!
!+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
!
      TYPE(BIEF_MESH),INTENT(INOUT) :: MESH3D
      TYPE(BIEF_OBJ), INTENT(INOUT) :: WCHU,TRAV1,TRAV2,TRAV3
      TYPE(BIEF_OBJ), INTENT(IN)    :: MASKEL,S,HN,U,V
      TYPE(BIEF_OBJ), INTENT(IN)    :: TA,UETCAR
      LOGICAL, INTENT(IN)           :: MSK
      INTEGER, INTENT(IN)           :: NPOIN2,NPOIN3,NPLAN,IELM3
!
      INTEGER ITRAC,ISUSP,IPLAN,IPOIN,IPOIN3,FLOC_TYPE2
!	  
!+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+-+
!
!     CONSTANT VALUE GIVEN HERE
!      
!*** Modif EGIS/CEREMA *************************************************   
!	  
! Indices à modifier selon modules intégrés
!
      INTEGER,PARAMETER :: ICOH1=6,ICOH2=7
!
! Modèle EPOC imposé ici (FLOC_TYPE2)
!
      DOUBLE PRECISION Cwmax, Ccr,lamba1,lamba2,wmin,wmax,gam1,delta1
	  DOUBLE PRECISION cloc,salin,wloc
	  
      FLOC_TYPE2=3
	  Cwmax=20
	  Ccr=60
      lamba1=0.085
	  lamba2=0.5	  
	  !do ITRAC=1,NTRAC
	  !  write(LU,*) 'TRAC ',ITRAC, ' = ',TA%ADR(ITRAC)%P%R(1)
	  !enddo
!	  
!***********************************************************************	  
	  
      DO ITRAC=IND_SED,IND_SED+NSUSP_TEL-1
        ISUSP=ITRAC-IND_SED+1
        DO IPOIN=1,NPOIN2
          DO IPLAN=1,NPLAN
            IPOIN3=(IPLAN-1)*NPOIN2+IPOIN
            WCHU%ADR(ITRAC)%P%R(IPOIN3) = XWC0(NUM_ISUSP_ICLA(ISUSP))
!			print *,XWC0(NUM_ISUSP_ICLA(ISUSP))
          ENDDO
        ENDDO
      ENDDO
!	   print *, FLOC,FLOC_TYPE2,CGEL,HINDER,HIND_TYPE
!
! 1. FLOCCULATION
!
      DO ITRAC=IND_SED,IND_SED+NSUSP_TEL-1
        ISUSP=ITRAC-IND_SED+1
        IF(TYPE_SED(NUM_ISUSP_ICLA(ISUSP)).EQ.'CO') THEN
          IF(FLOC) THEN
            IF(FLOC_TYPE2.EQ.1) THEN
!
!         APPLY REDUCTION DUE TO TURBULENT BREAKUP OF FLOCS
!
              CALL WCTURB(WCHU%ADR(ITRAC)%P,
     &              XWC0(NUM_ISUSP_ICLA(ISUSP)),U,V,
     &              TRAV1,TRAV2,TRAV3, S,MESH3D,IELM3,
     &              NPOIN2,NPLAN,TURBA,TURBB,MSK,MASKEL,UETCAR)
!
            ELSEIF(FLOC_TYPE2.EQ.2) THEN
!
!           SOULSBY FLOC MODEL
!
              IF(HINDER) THEN
                CALL OS('X=-(Y,C)',X=TRAV1,Y=TA%ADR(ITRAC)%P,C=CINI)
              ELSE
                CALL OS('X=Y     ',X=TRAV1,Y=TA%ADR(ITRAC)%P)
              ENDIF
!
              CALL SOULSBYFLOC3D(WCHU%ADR(ITRAC)%P,TRAV1%R,MESH3D,
     &                        NPOIN2,NPOIN3,NPLAN,HN,UETCAR%R)
!
!*** Modif EGIS/CEREMA *************************************************
!
! Adapter les indices de traceurs séd si activé (FLOC_TYPE2)
!
            ELSEIF(FLOC_TYPE2.EQ.3) THEN
			 !write(LU,*) 'VITCHU!!!!'
			 !print *, ITRAC, ISUSP
			 DO IPOIN=1,NPOIN2
              DO IPLAN=1,NPLAN
                IPOIN3=(IPLAN-1)*NPOIN2+IPOIN
			    salin=TA%ADR(1)%P%R(IPOIN3)
				
			    !IF (ITRAC.EQ.2) then
				IF (ITRAC.EQ.ICOH1) then
				  ! Sédiments plus légers				  
			      gam1=120.06
		          delta1=-3.36
			      wmin=0.0005
		          wmax=0.002
			      cloc=TA%ADR(ITRAC)%P%R(IPOIN3)
			      if (cloc.lt.Cwmax) then			      
					wloc= max(wmin,0.5*wmax*min(2.d0,cloc))
				  elseif (cloc.lt.Ccr) then
				    wloc=wmax*(max(0.05,(1.0-lamba1*cloc**lamba2)/
     &				     (1-lamba1*Cwmax**lamba2)))**4.65
			      elseif (cloc.ge.Ccr) then
					wloc=gam1*cloc**delta1
				  endif					
				  if (salin.gt.5) then
					wloc=max(wloc,wmin)
			      elseif (salin.le.5) then
				    wloc=max(wloc*salin/5,wmin)
				  endif					   
				  WCHU%ADR(ITRAC)%P%R(IPOIN3)=wloc
                  PRIVE%ADR(1)%P%R(IPOIN3)=wloc
				  
                !elseif (ITRAC.EQ.3) then
				elseif (ITRAC.EQ.ICOH2) then
				  ! Sédiments plus lourds				  
                  gam1=16.d0
				  !gam1=15.74d0
		          delta1=-3.04d0
			      wmin=0.0001d0
		          wmax=0.001d0
			      cloc=TA%ADR(ITRAC)%P%R(IPOIN3)
			      if (cloc.lt.Cwmax) then			      
					wloc= max(wmin,0.5*wmax*min(2.d0,cloc))
				  elseif (cloc.lt.Ccr) then
				    wloc=wmax*(max(0.05,(1.0-lamba1*cloc**lamba2)/
     &				     (1-lamba1*Cwmax**lamba2)))**4.65
			      elseif (cloc.ge.Ccr) then
					wloc=gam1*cloc**delta1
				  endif					
				  if (salin.gt.5) then
					wloc=max(wloc,wmin)
				  elseif (salin.le.5) then
				    wloc=max(wloc*salin/5.,wmin)
			      endif
						   
				  WCHU%ADR(ITRAC)%P%R(IPOIN3)=wloc
                  PRIVE%ADR(2)%P%R(IPOIN3)=wloc						   
			    endif
!				if (IPOIN.EQ.24249) then
!				print *,IPOIN,IPLAN,cloc,wloc,salin
!				print * ,TA%ADR(1)%P%R(IPOIN3),TA%ADR(2)%P%R(IPOIN3)
!				endif
			  ENDDO
			 ENDDO
			
			ELSE
!
              WRITE(LU,*) 'UNKNOWN FLOCCULATION FORMULA: ',FLOC_TYPE
              CALL PLANTE(1)
              STOP
!
            ENDIF
          ENDIF
!***********************************************************************
!
! 2. HINDERED SETTLING
!
! LIMIT THE CONCENTRATION TO CINI (IF HINDERED SETTLING IS ON) (tbe comment: no!
!                                  It only gets limited for the floc model)
!
          IF(HINDER) THEN
!		  print *, 'coucou hind'
!         we don't limit the concentration here, otherwise hindering won't happen
!           CALL OS('X=-(Y,C)',X=TRAV1,Y=TA%ADR(ITRAC)%P,C=CINI)
!           this copy of concentration is a bit unecessary.
!           Would be better to pass
!           a pointer and use double array in WCHIND
            CALL OS('X=Y     ',X=TRAV1,Y=TA%ADR(ITRAC)%P)
            CALL WCHIND(WCHU%ADR(ITRAC)%P%R,TRAV1,CINI,CGEL,NPOIN3,
     &               HIND_TYPE)
          ENDIF
        ENDIF
      ENDDO
!
!-----------------------------------------------------------------------
!
      RETURN
      END
